"""Run the published pilot acceptance in a fresh Python process for one workspace."""
import argparse
from collections import Counter
from contextlib import redirect_stdout
import importlib.util
import json
import locale
from pathlib import Path
import subprocess
import sys
import time
import unittest


PUBLISHED_ACCEPTANCE = Path(__file__).with_name('acceptance') / 'test_contract.py'

# The published 36-test inventory must not shrink when a test is removed.
PUBLISHED_TESTS = {
    'Task1': (
        'test_end_and_empty', 'test_generator', 'test_invalid_ranges',
        'test_order_and_slice', 'test_result_is_new_list_and_input_unchanged',
    ),
    'Task2': (
        'test_empty_inputs', 'test_later_input_mutations_do_not_change_result',
        'test_recursive_merge', 'test_replacement_types',
        'test_result_mutations_do_not_change_inputs',
    ),
    'Task3': (
        'test_cycles', 'test_dependency_chain_and_input_unchanged', 'test_empty_and_single',
        'test_generator_prerequisites', 'test_prerequisite_only_nodes_and_duplicates',
        'test_smallest_ready_node_after_each_step',
    ),
    'Task4': (
        'test_blank_physical_rows_are_ignored', 'test_empty_and_header_only',
        'test_explicit_empty_cells_are_records', 'test_invalid_headers',
        'test_missing_and_extra_cells', 'test_quoted_commas_newlines_and_quotes',
        'test_trim_headers_preserve_cells',
    ),
    'Task5': (
        'test_expiration_boundary', 'test_expired_entry_is_removed', 'test_falsey_values',
        'test_instances_and_missing_keys', 'test_invalid_ttl_preserves_existing_entry',
        'test_update_replaces_value_and_expiration',
    ),
    'Task6': (
        'test_atomic_rollback_after_valid_prefix', 'test_empty_returns_independent_dictionary',
        'test_generator', 'test_invalid_amount_types_and_values', 'test_missing_accounts',
        'test_ordered_transfers_and_conservation', 'test_same_account_with_and_without_sufficient_funds',
    ),
}


class Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.outcomes = []
        self.started = Counter()

    def startTest(self, test):
        super().startTest(test)
        self.started[test.id()] += 1

    def addSuccess(self, test):
        super().addSuccess(test)
        self.outcomes.append({'test': test.id(), 'task': type(test).__name__, 'passed': True})

    def addFailure(self, test, error):
        super().addFailure(test, error)
        self.outcomes.append({'test': test.id(), 'task': type(test).__name__, 'passed': False,
                              'detail': self._exc_info_to_string(error, test)})

    def addError(self, test, error):
        super().addError(test, error)
        self.outcomes.append({'test': test.id(), 'task': type(test).__name__, 'passed': False,
                              'detail': self._exc_info_to_string(error, test)})

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        test_id = test.id()
        task = type(getattr(test, 'test_case', test)).__name__
        if test_id.startswith(('setUpClass (', 'tearDownClass (')):
            task = test_id.rsplit('.', 1)[-1].removesuffix(')')
        self.outcomes.append({'test': test_id, 'task': task, 'passed': False, 'detail': reason})

    def addExpectedFailure(self, test, error):
        super().addExpectedFailure(test, error)
        self.outcomes.append({'test': test.id(), 'task': type(test).__name__, 'passed': False,
                              'detail': self.expectedFailures[-1][1]})

    def addSubTest(self, test, subtest, error):
        super().addSubTest(test, subtest, error)
        if error:
            self.outcomes.append({'test': subtest.id(), 'task': type(test).__name__, 'passed': False,
                                  'detail': self._exc_info_to_string(error, test)})


def score(workspace, acceptance=None):
    frozen = acceptance is None
    sys.path.insert(0, str(workspace.resolve()))
    spec = importlib.util.spec_from_file_location(
        'pilot_acceptance', PUBLISHED_ACCEPTANCE if frozen else acceptance)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    suite = unittest.defaultTestLoader.loadTestsFromModule(module)
    result = Results()
    started = time.perf_counter()
    suite.run(result)
    runtime = time.perf_counter() - started
    inventory = {}
    mismatches = []
    if frozen:
        expected = Counter(f'pilot_acceptance.{task}.{method}'
                           for task, methods in PUBLISHED_TESTS.items() for method in methods)
        passed = Counter(row['test'] for row in result.outcomes if row['passed'])
        missing = sorted((expected - result.started).elements())
        unexpected = sorted((result.started - expected).elements())
        missing_successes = sorted((expected - passed).elements())
        unexpected_successes = sorted((passed - expected).elements())
        inventory = {
            'missing_published_ids': missing, 'unexpected_test_ids': unexpected,
            'missing_published_success_ids': missing_successes,
            'unexpected_success_ids': unexpected_successes,
        }
        mismatches = missing + unexpected + missing_successes + unexpected_successes

    tasks = {}
    for name in PUBLISHED_TESTS:
        outcomes = [r['passed'] for r in result.outcomes if r['task'] == name]
        tasks[name] = (bool(outcomes) and all(outcomes)
                       and not any(test_id.startswith(f'pilot_acceptance.{name}.')
                                   for test_id in mismatches))
    return {'acceptance_mode': 'frozen' if frozen else 'diagnostic', **inventory,
            'tests_run': result.testsRun, 'tasks': tasks,
            'tasks_passed': sum(tasks.values()), 'task_count': len(tasks),
            'accepted': (frozen and not mismatches and result.wasSuccessful() and all(tasks.values())
                         and not result.skipped and not result.expectedFailures),
            'acceptance_runtime_seconds': runtime,
            'failures': [r for r in result.outcomes if not r['passed']],
            'skipped': len(result.skipped),
            'expected_failures': len(result.expectedFailures)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True, type=Path)
    parser.add_argument('--acceptance', type=Path,
                        help='diagnostic fixture only; cannot earn frozen acceptance')
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    mode = 'frozen' if args.acceptance is None else 'diagnostic'
    if not args.worker:
        command = [sys.executable, str(Path(__file__).resolve()), '--worker',
                   '--workspace', str(args.workspace.resolve())]
        if args.acceptance is not None:
            command += ['--acceptance', str(args.acceptance.resolve())]
        try:
            process = subprocess.run(command, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as error:
            diagnostics = error.stderr
            if isinstance(diagnostics, bytes):
                diagnostics = diagnostics.decode(locale.getpreferredencoding(False), errors='replace')
            if diagnostics:
                print(diagnostics, file=sys.stderr, end='')
            message = f'Acceptance worker timed out after {error.timeout} seconds'
            print(json.dumps({'acceptance_mode': mode, 'accepted': False, 'execution_error': message}))
            return 2
        print(process.stdout, end='')
        if process.stderr:
            print(process.stderr, file=sys.stderr, end='')
        return process.returncode
    try:
        # Keep fixture import and test output away from the worker's JSON payload.
        with redirect_stdout(sys.stderr):
            result = score(args.workspace, args.acceptance)
        print(json.dumps(result, indent=2))
        return 0 if result['accepted'] else 1
    except Exception as error:
        print(json.dumps({'acceptance_mode': mode, 'accepted': False, 'execution_error': str(error)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
