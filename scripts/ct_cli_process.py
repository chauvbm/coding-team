"""Bounded capture of one runner-owned process tree.

argv excludes the executable. Windows assigns the Job atomically at creation,
with no breakaway permission, before any child code runs. Other platforms fail before launch because process groups alone cannot prove
that descendants have not escaped.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import threading
import time

STDIN_LIMIT = 1_048_576
STDOUT_LIMIT = 16 * 1024 * 1024
STDERR_LIMIT = 262_144
_COMPACT_STRING_LIMIT = 4096
_PRESERVED_KEYS = frozenset({'command', 'cmd', 'error'})
_JOB_NAME = re.compile(r'Local\\coding-team-[0-9a-f]{32}', re.ASCII)


class ProcessError(RuntimeError):
    def __init__(self, reason, *, stopped=False, started=False):
        self.reason = reason
        self.stopped = stopped
        self.started = started
        super().__init__(reason)


@dataclass(frozen=True)
class Invocation:
    executable: Path
    argv: tuple[str, ...]
    cwd: Path
    env: dict[str, str]
    stdin: bytes = b''
    stdout_filter: Callable[[bytes], bytes] | None = None

    @property
    def args(self):
        return self.argv

    @property
    def stdin_bytes(self):
        return self.stdin


@dataclass(frozen=True)
class Capture:
    returncode: int | None
    stdout: bytes
    stderr: bytes
    reason: str
    stopped: bool


def _strict_json(payload: str):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = value
        return result
    return json.loads(
        payload,
        object_pairs_hook=pairs,
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError('nonfinite')),
    )


def _compact_value(value):
    if isinstance(value, str):
        if len(value) > _COMPACT_STRING_LIMIT:
            removed = len(value) - _COMPACT_STRING_LIMIT
            return f'{value[:_COMPACT_STRING_LIMIT]}...[truncated {removed} chars]', True
        return value, False
    if isinstance(value, list):
        compacted = None
        for index, item in enumerate(value):
            new_item, item_changed = _compact_value(item)
            if item_changed:
                if compacted is None:
                    compacted = list(value)
                compacted[index] = new_item
        return (compacted, True) if compacted is not None else (value, False)
    if isinstance(value, dict):
        compacted = None
        for key, item in value.items():
            if key in _PRESERVED_KEYS:
                continue
            new_item, item_changed = _compact_value(item)
            if item_changed:
                if compacted is None:
                    compacted = dict(value)
                compacted[key] = new_item
        return (compacted, True) if compacted is not None else (value, False)
    return value, False


def compact_json_line(line: bytes, keep: Callable[[dict], bool]) -> bytes:
    if line.endswith(b'\r\n'):
        raw = line[:-2]
    elif line.endswith(b'\n'):
        raw = line[:-1]
    else:
        raw = line
    try:
        event = _strict_json(raw.decode('utf-8', errors='strict'))
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return line
    if not isinstance(event, dict) or keep(event):
        return line
    try:
        compacted, changed = _compact_value(event)
        if not changed:
            return line
        return (json.dumps(compacted, ensure_ascii=True, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')
    except (UnicodeError, ValueError, RecursionError):
        return line


def new_job_identity():
    """Allocate an internal identity to persist before starting a Windows worker."""
    if os.name != 'nt':
        return None
    import ct_cli_windows_job as windows
    try:
        identity = {
            'name': windows.new_job_name(),
            'session_id': windows.current_session_id(),
        }
        boot = windows.boot_id()
        if type(boot) is int and boot >= 0:
            identity['boot_id'] = boot
        return identity
    except (windows.JobError, OSError):
        raise ProcessError('JOB_SESSION_UNAVAILABLE', stopped=True) from None


def _parse_job_identity(identity):
    if not isinstance(identity, dict):
        return None
    keys = set(identity)
    if keys not in ({'name', 'session_id'}, {'name', 'session_id', 'boot_id'}, {'name', 'session_id', 'boot'}):
        return None
    name, session_id = identity['name'], identity['session_id']
    if (not isinstance(name, str) or not _JOB_NAME.fullmatch(name)
            or type(session_id) is not int or session_id < 0):
        return None
    boot_id = identity.get('boot_id')
    if 'boot_id' in identity and (type(boot_id) is not int or boot_id < 0):
        return None
    return name, session_id, boot_id


def _job_name_in_session(identity, windows):
    parsed = _parse_job_identity(identity)
    if parsed is None:
        return None
    name, session_id, _ = parsed
    if session_id != windows.current_session_id():
        return None
    return name


def job_is_stopped(identity):
    """Check a persisted Job identity after acquiring the runner's OS lock."""
    if os.name != 'nt':
        return False
    import ct_cli_windows_job as windows
    try:
        parsed = _parse_job_identity(identity)
        if parsed is None:
            return False
        name, session_id, boot_id = parsed
        if session_id == windows.current_session_id():
            return windows.query_job_stopped(name)  # a missing Job counts as stopped
        # The Job lives in another session's namespace: it ended with a reboot or that session's logoff.
        if type(boot_id) is int:
            current_boot = windows.boot_id()
            if type(current_boot) is int and current_boot != boot_id:
                return True
        return not windows.session_exists(session_id)
    except (windows.JobError, OSError):
        return False


def _timeout(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value <= 0:
        raise ProcessError('INVALID_TIMEOUT', stopped=True)
    return float(value)


class _WindowsHandle:
    def __init__(self, job):
        self.job = job
        self._cancel = threading.Event()
        self._used = False

    def cancel(self):
        self._cancel.set()

    def wait(self, timeout):
        if self._used:
            raise ProcessError('ALREADY_WAITED', started=True)
        self._used = True
        try:
            timeout = _timeout(timeout)
        except ProcessError:
            try:
                self.job.close()
            finally:
                raise ProcessError('INVALID_TIMEOUT', stopped=False, started=True) from None
        import ct_cli_windows_job as windows
        deadline = time.monotonic() + timeout
        reason, stopped, rc, out, err = 'EXITED', False, None, b'', b''
        try:
            while True:
                state = self.job.poll()
                if self._cancel.is_set():
                    reason = 'CANCELLED'
                    break
                if not state.active_processes and state.root_exit_code is not None:
                    stopped = True
                    break
                if time.monotonic() >= deadline:
                    reason = 'TIMEOUT'
                    break
                time.sleep(.005)
            if not stopped:
                self.job.terminate()
                stop_deadline = time.monotonic() + 3
                while time.monotonic() < stop_deadline:
                    state = self.job.poll()
                    if not state.active_processes and state.root_exit_code is not None:
                        stopped = True
                        break
                    time.sleep(.005)
            if stopped:
                output = self.job.get_output()
                rc, out, err = output.exit_code, output.stdout, output.stderr
                if reason == 'EXITED' and output.overflow:
                    reason = 'OUTPUT_LIMIT'
        except KeyboardInterrupt:
            # This catch never infers tree death from root-process death.
            reason = 'CANCELLED'
            try:
                self.job.terminate()
                stop_deadline = time.monotonic() + 3
                while time.monotonic() < stop_deadline:
                    state = self.job.poll()
                    if not state.active_processes and state.root_exit_code is not None:
                        stopped = True
                        break
                    time.sleep(.005)
            except windows.JobError:
                stopped = False
        except (windows.JobError, OSError):
            reason = 'PROCESS_IO_FAILED'
        finally:
            try:
                self.job.close()
            except (windows.JobError, OSError):
                reason = 'PROCESS_IO_FAILED'
                stopped = False
        return Capture(rc, out, err, reason, stopped)


def start(invocation, *, job_identity=None):
    if (not isinstance(invocation, Invocation) or not invocation.executable.is_absolute()
            or not invocation.cwd.is_absolute() or not invocation.cwd.is_dir()
            or not invocation.executable.is_file() or not isinstance(invocation.stdin, bytes)
            or len(invocation.stdin) > STDIN_LIMIT
            or (invocation.stdout_filter is not None and not callable(invocation.stdout_filter))):
        raise ProcessError('INVALID_INVOCATION', stopped=True)
    values = (str(invocation.executable), str(invocation.cwd), *invocation.argv)
    if any(not isinstance(value, str) or '\0' in value for value in values):
        raise ProcessError('INVALID_INVOCATION', stopped=True)
    if os.name == 'nt':
        import ct_cli_windows_job as windows
        try:
            name = _job_name_in_session(job_identity, windows) if job_identity is not None else None
            if job_identity is not None and name is None:
                raise windows.JobError('JOB_SESSION_UNAVAILABLE')
            job = windows.spawn_suspended(
                invocation,
                job_name=name,
                stdout_limit=STDOUT_LIMIT,
                stderr_limit=STDERR_LIMIT,
                stdout_filter=invocation.stdout_filter,
            )
        except (windows.JobError, OSError, ValueError):
            # Setup can only create a suspended root. There was no call to resume it.
            raise ProcessError('PROCESS_START_FAILED', started=False) from None
        try:
            job.resume()
        except (windows.JobError, OSError, RuntimeError):
            try:
                job.close()
            finally:
                raise ProcessError('PROCESS_START_FAILED', stopped=False, started=True) from None
        return _WindowsHandle(job)
    raise ProcessError('UNSUPPORTED_PLATFORM', stopped=True)
