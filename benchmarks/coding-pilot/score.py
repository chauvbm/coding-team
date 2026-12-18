"""Run the published pilot acceptance in a fresh Python process for one workspace."""
import argparse
import codecs
from collections import Counter
from contextlib import ExitStack, contextmanager, redirect_stdout
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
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


@contextmanager
def diagnostic_log():
    # Reopening gives the reader its own offset while descendants may still write.
    if os.name == 'nt':
        def share_delete(path, flags):
            return os.open(path, flags | os.O_TEMPORARY)

        with tempfile.TemporaryFile() as writer, open(writer.name, 'rb', opener=share_delete) as reader:
            yield writer, reader
    else:
        with tempfile.NamedTemporaryFile(delete=False) as writer, ExitStack() as stack:
            try:
                reader = stack.enter_context(open(writer.name, 'rb'))
            finally:
                # Unlink while both handles are open, before collecting any results.
                Path(writer.name).unlink(missing_ok=True)
            yield writer, reader


def forward_diagnostics(*logs, console_encoding=None):
    # Disk-backed streams avoid pipe EOF waits if a worker leaves descendants.
    stderr = sys.stderr
    if stderr is None:
        return
    buffer = getattr(stderr, 'buffer', None)
    # Do not enqueue bytes in real stderr: CPython retries a failed buffered
    # flush at shutdown and can replace the scorer's exit code with 120.
    raw = getattr(buffer, 'raw', buffer) if stderr is sys.__stderr__ else None
    encoding = console_encoding or ('utf-8' if buffer is None else None)
    target = raw if raw is not None else (stderr if encoding else buffer)
    encoder = (codecs.getincrementalencoder(stderr.encoding)(errors=stderr.errors)
               if raw is not None and encoding else None)

    def emit(data):
        try:
            if data and encoder is not None:
                data = encoder.encode(data.replace('\n', '\r\n') if os.name == 'nt' else data)
            if raw is not None and isinstance(data, bytes):
                data = memoryview(data)
            while data:
                written = target.write(data)
                if written is None and target is stderr:
                    return True  # A text adapter may report errors without returning a count.
                if not written:
                    return False
                data = data[written:]
            return True
        except (OSError, ValueError):  # Closed or unwritable diagnostic sink.
            return False

    for log in logs:
        remaining = os.fstat(log.fileno()).st_size
        log.seek(0)
        decoder = codecs.getincrementaldecoder(encoding)(errors='replace') if encoding else None
        while remaining:
            chunk = log.read(min(remaining, 64 * 1024))
            if not chunk:
                break
            if not emit(decoder.decode(chunk) if decoder else chunk):
                return
            remaining -= len(chunk)
        if decoder is not None and not emit(decoder.decode(b'', final=True)):
            return
    if raw is None:
        try:
            stderr.flush()
        except (OSError, ValueError):
            pass


def worker(args, mode):
    try:
        with redirect_stdout(sys.stderr):
            payload = score(args.workspace, args.acceptance)
        return payload, 0 if payload['accepted'] else 1
    except Exception as error:
        return {'acceptance_mode': mode, 'accepted': False, 'execution_error': str(error)}, 2


def run_worker(args, mode):
    failure = {'acceptance_mode': mode, 'accepted': False}
    try:
        with (tempfile.TemporaryDirectory(prefix='coding-pilot-score-') as directory,
              diagnostic_log() as (stdout, stdout_reader), diagnostic_log() as (stderr, stderr_reader)):
            result_path = Path(directory) / 'result.json'
            command = [sys.executable, str(Path(__file__).resolve()),
                       '--worker', str(result_path), '--workspace', str(args.workspace.resolve())]
            if args.acceptance is not None:
                command += ['--acceptance', str(args.acceptance.resolve())]
            # Redirecting a Windows console stream to a file changes Python's default encoding.
            stderr_stream = sys.stderr
            console_encoding = (getattr(stderr_stream, 'encoding', None)
                                if os.name == 'nt' and stderr_stream is not None
                                and not getattr(stderr_stream, 'closed', False)
                                and stderr_stream.isatty() else None)
            env = dict(os.environ, PYTHONIOENCODING=console_encoding) if console_encoding else None
            try:
                run = subprocess.run(command, stdout=stdout, stderr=stderr, env=env, timeout=60)
            finally:
                forward_diagnostics(stdout_reader, stderr_reader, console_encoding=console_encoding)
            payload = json.loads(result_path.read_text(encoding='utf-8'))
        if not isinstance(payload, dict) or not isinstance(payload.get('accepted'), bool):
            raise ValueError('worker did not emit an acceptance object')
        code = run.returncode
        if code in (0, 1) and (type(payload.get('tests_run')) is not int or payload['tests_run'] < 0
                              or not isinstance(payload.get('tasks'), dict)):
            raise ValueError('worker did not emit a test report')
        success = payload['accepted']
        if payload.get('acceptance_mode') != mode or (mode == 'diagnostic' and success):
            raise ValueError('worker acceptance mode mismatch')
        if (code not in (0, 1, 2) or (code == 0) != success
                or (code == 2) != ('execution_error' in payload)
                or (code == 2 and not isinstance(payload['execution_error'], str))):
            raise ValueError(f'worker exit/result mismatch (exit {code})')
        return payload, code
    except subprocess.TimeoutExpired as error:
        return {**failure, 'execution_error': f'Acceptance worker timed out after {error.timeout} seconds'}, 2
    except Exception as error:
        return {**failure, 'execution_error': f'{type(error).__name__}: {error}'}, 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True, type=Path)
    parser.add_argument('--acceptance', type=Path,
                        help='diagnostic fixture only; cannot earn frozen acceptance')
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    mode = 'frozen' if args.acceptance is None else 'diagnostic'
    if args.worker is not None:
        payload, code = worker(args, mode)
        args.worker.write_text(json.dumps(payload), encoding='utf-8')
    else:
        payload, code = run_worker(args, mode)
        print(json.dumps(payload, indent=2))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
