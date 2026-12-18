"""Replay frozen external-module acceptance; no model or network calls."""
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
        payload = {'tests_run': result.testsRun, 'skipped': len(result.skipped),
            'expected_failures': len(result.expectedFailures),
            'missing_successful_ids': missing, 'unexpected_successful_ids': unexpected,
            'accepted': accepted,
            'failures': [{'test': test.id(), 'detail': detail}
                         for test, detail in result.failures + result.errors + result.expectedFailures]}
        return payload, 0 if accepted else 1
    except Exception as error:
        return {'accepted': False, 'execution_error': str(error)}, 2


def run_worker(args):
    try:
        with (tempfile.TemporaryDirectory(prefix='external-sources-score-') as directory,
              diagnostic_log() as (stdout, stdout_reader), diagnostic_log() as (stderr, stderr_reader)):
            result_path = Path(directory) / 'result.json'
            command = [sys.executable, str(Path(__file__).resolve()),
                       '--worker', str(result_path), '--workspace', str(args.workspace.resolve())]
            # Redirecting a Windows console stream to a file changes Python's default encoding.
            stderr_stream = sys.stderr
            console_encoding = (getattr(stderr_stream, 'encoding', None)
                                if os.name == 'nt' and stderr_stream is not None
                                and not getattr(stderr_stream, 'closed', False)
                                and stderr_stream.isatty() else None)
            env = dict(os.environ, PYTHONIOENCODING=console_encoding) if console_encoding else None
            try:
                run = subprocess.run(command, stdout=stdout, stderr=stderr, env=env, timeout=45)
            finally:
                forward_diagnostics(stdout_reader, stderr_reader, console_encoding=console_encoding)
            payload = json.loads(result_path.read_text(encoding='utf-8'))
        if not isinstance(payload, dict) or not isinstance(payload.get('accepted'), bool):
            raise ValueError('worker did not emit an acceptance object')
        code = run.returncode
        if code in (0, 1) and (type(payload.get('tests_run')) is not int or payload['tests_run'] < 0
                              or not isinstance(payload.get('failures'), list)):
            raise ValueError('worker did not emit a test report')
        success = payload['accepted']
        if (code not in (0, 1, 2) or (code == 0) != success
                or (code == 2) != ('execution_error' in payload)
                or (code == 2 and not isinstance(payload['execution_error'], str))):
            raise ValueError(f'worker exit/result mismatch (exit {code})')
        return payload, code
    except subprocess.TimeoutExpired:
        return {'accepted': False, 'execution_error': 'acceptance exceeded 45 seconds'}, 2
    except Exception as error:
        return {'accepted': False, 'execution_error': f'{type(error).__name__}: {error}'}, 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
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
