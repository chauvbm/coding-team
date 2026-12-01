"""Bounded capture of one runner-owned process tree.

argv excludes the executable. Windows assigns the Job atomically at creation,
with no breakaway permission, before any child code runs. Other platforms fail before launch because process groups alone cannot prove
that descendants have not escaped.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import threading
import time

STDOUT_LIMIT = 1_048_576
STDERR_LIMIT = 262_144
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


def new_job_identity():
    """Allocate an internal identity to persist before starting a Windows worker."""
    if os.name != 'nt':
        return None
    import ct_cli_windows_job as windows
    try:
        return {'name': windows.new_job_name(), 'session_id': windows.current_session_id()}
    except (windows.JobError, OSError):
        raise ProcessError('JOB_SESSION_UNAVAILABLE', stopped=True) from None


def _job_name_in_session(identity, windows):
    if not isinstance(identity, dict) or set(identity) != {'name', 'session_id'}:
        return None
    name, session_id = identity['name'], identity['session_id']
    if (not isinstance(name, str) or not _JOB_NAME.fullmatch(name)
            or type(session_id) is not int or session_id != windows.current_session_id()):
        return None
    return name


def job_is_stopped(identity):
    """Check a persisted Job identity after acquiring the runner's OS lock."""
    if os.name != 'nt':
        return False
    import ct_cli_windows_job as windows
    try:
        name = _job_name_in_session(identity, windows)
        return name is not None and windows.query_job_stopped(name)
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
                if state.overflow:
                    reason = 'OUTPUT_LIMIT'
                    break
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
                if output.overflow:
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
            or len(invocation.stdin) > STDOUT_LIMIT):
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
            job = windows.spawn_suspended(invocation, job_name=name)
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
