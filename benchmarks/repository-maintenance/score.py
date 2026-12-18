"""Score repository maintenance in a separate process; no agent invocation."""
import argparse
import codecs
from collections import Counter
from contextlib import ExitStack, contextmanager, redirect_stdout
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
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
# The unchanged historical fixture only reports a textual reason. Never use this in live scoring.
FROZEN_WINDOWS_SKIP = re.compile(r'symlink unavailable: \[WinError (?:50|1314)\] [^\r\n]+')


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


def worker(args):
    try:
        os.environ['MAINTENANCE_WORKSPACE'] = str(args.workspace.resolve())
        with redirect_stdout(sys.stderr):
            filename = 'acceptance.py' if args.frozen_replay else 'acceptance-live.py'
            spec = importlib.util.spec_from_file_location(
                'maintenance_acceptance', Path(__file__).with_name(filename))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            result = Results()
            unittest.defaultTestLoader.loadTestsFromModule(module).run(result)
        coverage_ids, coverage_limits, unexpected_skips = Counter(), [], []
        for test, detail in result.skipped:
            test_id = test.id()
            confirmed = test_id in SYMLINK_IDS and (
                os.name == 'nt' and FROZEN_WINDOWS_SKIP.fullmatch(detail)
                if args.frozen_replay else module.confirms_symlink_skip(test, detail)
            )
            if confirmed:
                coverage_ids[test_id] += 1
                coverage_limits.append(detail)
            else:
                unexpected_skips.append((test, f'unexpected skip: {detail}'))
        passed = (result.wasSuccessful() and not result.expectedFailures and not unexpected_skips
                  and result.started == FROZEN_IDS and result.successes + coverage_ids == FROZEN_IDS)
        payload = {'tests_run': result.testsRun, 'skipped': len(result.skipped),
            'passed_available_checks': passed, 'accepted': passed and result.successes == FROZEN_IDS,
            'expected_failures': len(result.expectedFailures),
            'missing_successful_ids': sorted((FROZEN_IDS - result.successes).elements()),
            'unexpected_successful_ids': sorted((result.successes - FROZEN_IDS).elements()),
            'failures': [{'test': test.id(), 'detail': detail}
                         for test, detail in (result.failures + result.errors + result.expectedFailures
                                              + unexpected_skips)],
            'coverage_limits': coverage_limits}
        return payload, 0 if passed else 1
    except Exception as error:
        return {'accepted': False, 'execution_error': str(error)}, 2


def run_worker(args):
    try:
        with (tempfile.TemporaryDirectory(prefix='repository-maintenance-score-') as directory,
              diagnostic_log() as (stdout, stdout_reader), diagnostic_log() as (stderr, stderr_reader)):
            result_path = Path(directory) / 'result.json'
            command = [sys.executable, str(Path(__file__).resolve()),
                       '--worker', str(result_path), '--workspace', str(args.workspace.resolve())]
            if args.frozen_replay:
                command.append('--frozen-replay')
            # Redirecting a Windows console stream to a file changes Python's default encoding.
            stderr_stream = sys.stderr
            console_encoding = (getattr(stderr_stream, 'encoding', None)
                                if os.name == 'nt' and stderr_stream is not None
                                and not getattr(stderr_stream, 'closed', False)
                                and stderr_stream.isatty() else None)
            env = dict(os.environ, PYTHONIOENCODING=console_encoding) if console_encoding else None
            try:
                run = subprocess.run(command, stdout=stdout, stderr=stderr, env=env, timeout=120)
            finally:
                forward_diagnostics(stdout_reader, stderr_reader, console_encoding=console_encoding)
            payload = json.loads(result_path.read_text(encoding='utf-8'))
        if not isinstance(payload, dict) or not isinstance(payload.get('accepted'), bool):
            raise ValueError('worker did not emit an acceptance object')
        code = run.returncode
        if code in (0, 1) and (type(payload.get('tests_run')) is not int or payload['tests_run'] < 0
                              or not isinstance(payload.get('failures'), list)):
            raise ValueError('worker did not emit a test report')
        # Symlink coverage limits may pass available checks without full acceptance.
        success = payload.get('passed_available_checks', False)
        if ((code != 2 and not isinstance(payload.get('passed_available_checks'), bool))
                or (payload['accepted'] and not success) or (code == 2 and success)):
            raise ValueError('worker maintenance acceptance mismatch')
        if (code not in (0, 1, 2) or (code == 0) != success
                or (code == 2) != ('execution_error' in payload)
                or (code == 2 and not isinstance(payload['execution_error'], str))):
            raise ValueError(f'worker exit/result mismatch (exit {code})')
        return payload, code
    except subprocess.TimeoutExpired as error:
        return {'accepted': False, 'execution_error': f'Maintenance acceptance timed out after {error.timeout} seconds'}, 2
    except Exception as error:
        return {'accepted': False, 'execution_error': f'{type(error).__name__}: {error}'}, 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--frozen-replay', action='store_true', help='run the unchanged historical checks')
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker is not None:
        payload, code = worker(args)
        args.worker.write_text(json.dumps(payload), encoding='utf-8')
    else:
        payload, code = run_worker(args)
        print(json.dumps(payload, indent=2))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
