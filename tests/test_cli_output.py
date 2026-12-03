"""JSONL compaction and bounded capture through the Windows process runner."""

from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import ct_cli_process as process
import ct_cli_windows_job as windows


def json_line(event, ending=b'\n'):
    return json.dumps(event, ensure_ascii=False).encode('utf-8') + ending


def compact(line):
    return process.compact_json_line(line, lambda event: event.get('type') == 'complete')


def invocation(code, cwd, *, stdin=b'', stdout_filter=None):
    return process.Invocation(Path(sys.executable).resolve(), ('-c', code), cwd, dict(os.environ),
                              stdin=stdin, stdout_filter=stdout_filter)


class WindowsJobRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.identity = {'name': 'Local\\coding-team-' + 'a' * 32, 'session_id': 7, 'boot_id': 42}
        self.enterContext(patch.object(process, 'os', SimpleNamespace(name='nt')))
        self.enterContext(patch.multiple(
            windows, current_session_id=Mock(return_value=7), query_job_stopped=Mock(return_value=True),
            session_exists=Mock(return_value=True), boot_id=Mock(return_value=42)))

    def test_same_session_uses_job_state_including_legacy_identity(self):
        legacy = {'name': self.identity['name'], 'session_id': self.identity['session_id']}
        for identity, stopped in ((self.identity, False), (legacy, True), (dict(legacy, boot=1234.5), True)):
            with self.subTest(identity=identity, stopped=stopped):
                windows.query_job_stopped.reset_mock()
                windows.query_job_stopped.return_value = stopped
                self.assertIs(process.job_is_stopped(identity), stopped)
                windows.query_job_stopped.assert_called_once_with(identity['name'])
        windows.session_exists.assert_not_called()

    def test_other_session_requires_logoff_or_reboot_to_confirm_stop(self):
        windows.current_session_id.return_value = 8
        for exists, current_boot, stopped in ((False, 42, True), (True, 42, False),
                                              (True, None, False), (True, 43, True)):
            with self.subTest(exists=exists, current_boot=current_boot):
                windows.boot_id.return_value = current_boot
                windows.session_exists.return_value = exists
                self.assertIs(process.job_is_stopped(self.identity), stopped)
        windows.query_job_stopped.assert_not_called()

    def test_legacy_identities_from_another_session_use_session_liveness(self):
        windows.current_session_id.return_value = 8
        legacy = {'name': self.identity['name'], 'session_id': self.identity['session_id']}
        for identity in (legacy, dict(legacy, boot=1234.5)):
            for session_exists in (True, False):
                with self.subTest(identity=identity, session_exists=session_exists):
                    windows.session_exists.reset_mock()
                    windows.session_exists.return_value = session_exists
                    self.assertIs(process.job_is_stopped(identity), not session_exists)
                    windows.session_exists.assert_called_once_with(7)
        windows.boot_id.assert_not_called()
        windows.query_job_stopped.assert_not_called()

    def test_job_recovery_ignores_wall_clock_jumps(self):
        windows.current_session_id.return_value = 8
        with patch('time.time') as clock, patch('time.time_ns') as clock_ns:
            for timestamp in (2_000_000_000, 1_000_000_000, 3_000_000_000):
                with self.subTest(timestamp=timestamp):
                    clock.return_value = timestamp
                    clock_ns.return_value = timestamp * 1_000_000_000
                    windows.boot_id.return_value = 42
                    self.assertIs(process.job_is_stopped(self.identity), False)
                    windows.boot_id.return_value = 43
                    self.assertIs(process.job_is_stopped(self.identity), True)
        clock.assert_not_called()
        clock_ns.assert_not_called()

    def test_new_identity_records_boot_id_when_available(self):
        with patch.object(windows, 'new_job_name', return_value=self.identity['name']):
            self.assertEqual(process.new_job_identity(), self.identity)
            windows.boot_id.return_value = None
            self.assertEqual(process.new_job_identity(), {'name': self.identity['name'], 'session_id': 7})

    def test_malformed_identity_and_os_errors_do_not_confirm_stop(self):
        for identity in (None, dict(self.identity, name='invalid'),
                         dict(self.identity, session_id=True), dict(self.identity, boot_id='42')):
            with self.subTest(identity=identity):
                self.assertIs(process.job_is_stopped(identity), False)
        windows.query_job_stopped.assert_not_called()
        windows.query_job_stopped.side_effect = OSError('job status unavailable')
        self.assertIs(process.job_is_stopped(self.identity), False)
        windows.current_session_id.return_value = 8
        windows.session_exists.side_effect = OSError('session enumeration unavailable')
        self.assertIs(process.job_is_stopped(self.identity), False)


class WindowsBootIdTests(unittest.TestCase):
    def test_reads_boot_id_dword_and_handles_unavailable_value(self):
        key = object()
        registry = SimpleNamespace(HKEY_LOCAL_MACHINE=object(), KEY_READ=1, REG_DWORD=4,
                                   OpenKey=Mock(return_value=nullcontext(key)), QueryValueEx=Mock())
        with patch.object(windows, 'winreg', registry):
            for value, kind, expected in ((42, registry.REG_DWORD, 42), ('42', 1, None)):
                with self.subTest(value=value, kind=kind):
                    registry.QueryValueEx.reset_mock()
                    registry.QueryValueEx.return_value = (value, kind)
                    self.assertEqual(windows.boot_id(), expected)
                    registry.QueryValueEx.assert_called_once_with(key, 'BootId')
            registry.OpenKey.side_effect = PermissionError('registry key is unreadable')
            self.assertIsNone(windows.boot_id())
        registry.OpenKey.assert_called_with(registry.HKEY_LOCAL_MACHINE, windows._BOOT_ID_KEY,
                                           0, registry.KEY_READ)


class CompactJsonLineTests(unittest.TestCase):
    def test_keep_predicate_receives_event_and_preserves_original_bytes(self):
        event = {'type': 'complete', 'text': 'x' * 5000}
        line = json_line(event, b'\r\n')
        keep = Mock(return_value=True)

        self.assertIs(process.compact_json_line(line, keep), line)
        keep.assert_called_once_with(event)

    def test_character_limit_and_exact_truncation_marker(self):
        boundary = '\u00e9' * 4096
        unchanged = json_line({'text': boundary}, b'\r\n')
        self.assertIs(compact(unchanged), unchanged)

        crlf_line = json_line({'text': boundary + 'x'}, b'\r\n')
        filtered = compact(crlf_line)
        self.assertTrue(filtered.endswith(b'\n'))
        self.assertEqual(json.loads(filtered), {'text': boundary + '...[truncated 1 chars]'})

    def test_compacted_event_escapes_unicode_line_separators(self):
        separators = 'a\u2028b\u2029c\u0085d'
        event = {'separators': separators, 'text': 'x' * 4100}

        filtered = compact(json_line(event, b'\r\n'))

        self.assertTrue(filtered.isascii())
        self.assertIn(rb'a\u2028b\u2029c\u0085d', filtered)
        self.assertEqual(json.loads(filtered), {'separators': separators,
                                               'text': 'x' * 4096 + '...[truncated 4 chars]'})

    def test_nested_dicts_and_lists_preserve_command_and_error_fields(self):
        long_text = 'x' * 4100
        error = {'message': long_text, 'details': [long_text]}
        event = {'details': [{'command': long_text, 'cmd': long_text, 'error': error,
                              'output': [long_text, 1, None, {'error': long_text}]}]}
        expected = {'details': [{'command': long_text, 'cmd': long_text, 'error': error,
                                 'output': [long_text[:4096] + '...[truncated 4 chars]', 1, None,
                                            {'error': long_text}]}]}

        self.assertEqual(json.loads(compact(json_line(event))), expected)

    def test_compact_value_returns_unchanged_containers_by_identity(self):
        sibling = ['short', {'text': 'x' * 4096}]
        event = {'details': sibling, 'error': {'message': 'x' * 5000}}
        for value in (sibling, event):
            with self.subTest(container=type(value).__name__):
                compacted, changed = process._compact_value(value)
                self.assertFalse(changed)
                self.assertIs(compacted, value)

    def test_compact_value_copies_only_containers_on_the_changed_path(self):
        sibling = ['short']
        long_text = 'x' * 4097
        item = {'text': long_text, 'sibling': sibling}
        items = [item]
        event = {'items': items}

        compacted, changed = process._compact_value(event)

        self.assertTrue(changed)
        self.assertIsNot(compacted, event)
        self.assertIsNot(compacted['items'], items)
        self.assertIsNot(compacted['items'][0], item)
        self.assertIs(compacted['items'][0]['sibling'], sibling)
        self.assertEqual(compacted['items'][0]['text'], 'x' * 4096 + '...[truncated 1 chars]')
        self.assertEqual(event['items'][0]['text'], long_text)

    def test_unsafe_to_parse_and_non_dict_lines_pass_through(self):
        long_text = b'x' * 4097
        cases = {
            'invalid JSON': b'{"text":"' + long_text + b'"\n',
            'duplicate keys': b'{"nested":{"text":"short","text":"' + long_text + b'"}}\n',
            'NaN': b'{"number":NaN,"text":"' + long_text + b'"}\n',
            'bad UTF-8': b'{"text":"' + long_text + b'\xff"}\n',
            'non-dict': b'["' + long_text + b'"]\n',
        }
        keep = Mock(return_value=False)

        for case, line in cases.items():
            with self.subTest(case=case):
                self.assertIs(process.compact_json_line(line, keep), line)
        keep.assert_not_called()


class InvocationLimitTests(unittest.TestCase):
    def test_stdin_over_limit_is_rejected_before_launch(self):
        limit = 1024 * 1024
        self.assertEqual(process.STDIN_LIMIT, limit)
        request = invocation('raise AssertionError("unexpected launch")', Path(__file__).resolve().parent,
                             stdin=b'x' * (limit + 1))

        with self.assertRaises(process.ProcessError) as raised:
            process.start(request)
        self.assertEqual(raised.exception.reason, 'INVALID_INVOCATION')
        self.assertFalse(raised.exception.started)


class FilteredPipeTests(unittest.TestCase):
    def test_single_json_line_over_stdout_limit_can_still_be_compacted(self):
        limit = 8192
        line = json_line({'text': 'x' * 16000})
        pipe = windows._Pipe(None, limit=limit, line_filter=compact)

        pipe._feed(line[:10000])
        pipe._feed(line[10000:])
        pipe._finish()

        self.assertFalse(pipe.overflow, 'raw bytes exceeded the cap before the line could be filtered')
        self.assertEqual(json.loads(pipe.output)['text'], 'x' * 4096 + '...[truncated 11904 chars]')

    def test_raw_line_limit_is_independent_of_chunk_boundaries(self):
        limit = 8192
        raw_limit = 4 * limit
        overhead = len(json_line({'text': ''}))
        for size in (raw_limit + 1, raw_limit - 1):
            text_size = size - overhead
            line = json_line({'text': 'x' * text_size})
            for split in (0, 1, limit, raw_limit // 2, len(line) - 1):
                with self.subTest(size=size, split=split):
                    line_filter = Mock(side_effect=compact)
                    pipe = windows._Pipe(None, limit=limit, line_filter=line_filter)
                    if split:
                        pipe._feed(line[:split])
                    pipe._feed(line[split:])
                    pipe._finish()

                    self.assertEqual(pipe.overflow, size > raw_limit)
                    if size > raw_limit:
                        line_filter.assert_not_called()
                    else:
                        line_filter.assert_called_once_with(line)
                        self.assertEqual(json.loads(pipe.output)['text'],
                                         'x' * 4096 + f'...[truncated {text_size - 4096} chars]')


@unittest.skipUnless(os.name == 'nt', 'live capture requires Windows Jobs')
class LiveOutputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def capture(self, code, *, stdout_filter=None):
        result = process.start(invocation(code, self.root, stdout_filter=stdout_filter)).wait(10)
        self.assertEqual((result.reason, result.returncode, result.stopped), ('EXITED', 0, True))
        return result

    def test_stdout_limit_applies_to_compacted_stream(self):
        last = b'{ "type": "complete", "last": true }\n'
        code = (
            'import json, sys\n'
            'out = sys.stdout.buffer\n'
            'event = json.dumps({"type": "tool", "text": "x" * (256 * 1024)}).encode() + b"\\n"\n'
            'for _ in range(80):\n'
            '    out.write(event)\n'
            f'out.write({last!r})\n'
        )
        capture = self.capture(code, stdout_filter=compact)
        self.assertLess(len(capture.stdout), 512 * 1024)
        lines = capture.stdout.splitlines(keepends=True)
        self.assertEqual(len(lines), 81)
        self.assertEqual(json.loads(lines[0])['text'], 'x' * 4096 + '...[truncated 258048 chars]')
        self.assertEqual(lines[-1], last)

    def test_stderr_retains_only_its_last_256_kib(self):
        limit = 256 * 1024
        start, end = b'start of retained tail\n', b'end of retained tail\n'
        middle_size = limit - len(start) - len(end)
        code = (
            'import sys\n'
            'err = sys.stderr.buffer\n'
            'err.write(b"discard" * 10000)\n'
            f'err.write({start!r} + b"x" * {middle_size} + {end!r})\n'
        )
        capture = self.capture(code)
        self.assertEqual(len(capture.stderr), limit)
        self.assertEqual(capture.stderr, start + b'x' * middle_size + end)

    def test_final_line_without_newline_is_filtered_at_eof(self):
        code = 'import sys; sys.stdout.buffer.write(b\'{"text":"\' + b"x" * 5000 + b\'"}\')'
        capture = self.capture(code, stdout_filter=compact)
        self.assertEqual(json.loads(capture.stdout), {'text': 'x' * 4096 + '...[truncated 904 chars]'})

    def test_raising_filter_passes_raw_line_and_continues(self):
        raw = b'{ "text": "original spacing" }\r\n'
        code = f'import sys; sys.stdout.buffer.write({raw!r} + b"next\\n")'

        def filter_line(line):
            if line == raw:
                raise ValueError('fixture filter failure')
            return b'filtered\n'

        capture = self.capture(code, stdout_filter=filter_line)
        self.assertEqual(capture.stdout, raw + b'filtered\n')

    def test_timeout_and_cancel_take_precedence_over_stdout_overflow(self):
        code = 'import sys, time; sys.stdout.buffer.write(b"ready\\n"); sys.stdout.flush(); time.sleep(30)'
        for reason in ('TIMEOUT', 'CANCELLED'):
            with self.subTest(reason=reason), patch.object(process, 'STDOUT_LIMIT', 32):
                filtered = threading.Event()

                def filter_line(_line):
                    filtered.set()
                    return b'x' * 33

                handle = process.start(invocation(code, self.root, stdout_filter=filter_line))
                ready = filtered.wait(5)
                if reason == 'CANCELLED' or not ready:
                    handle.cancel()
                capture = handle.wait(.1)
                self.assertTrue(ready, 'child did not reach the filter')
                self.assertEqual(capture.stdout, b'x' * 32)
                self.assertEqual((capture.reason, capture.stopped), (reason, True))


if __name__ == '__main__':
    unittest.main()
