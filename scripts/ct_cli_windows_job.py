"""Windows process-tree containment for the external worker runner."""

from __future__ import annotations

from contextlib import ExitStack
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Callable, Protocol
import uuid


class LaunchSpec(Protocol):
    executable: Path
    args: tuple[str, ...]
    cwd: Path
    env: dict[str, str]
    stdin_bytes: bytes


@dataclass(frozen=True)
class JobState:
    root_exit_code: int | None
    active_processes: int
    overflow: bool


@dataclass(frozen=True)
class CapturedOutput:
    exit_code: int
    stdout: bytes
    stderr: bytes
    overflow: bool


class JobError(RuntimeError):
    def __init__(self, code: str, winerror: int | None = None):
        self.code = code
        self.winerror = winerror
        super().__init__(code if winerror is None else f'{code} (Win32 {winerror})')


_DWORD_PTR = C.c_size_t
_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_QUERY = 0x0004
_JOB_BASIC_ACCOUNTING = 1
_JOB_EXTENDED_LIMITS = 9
_ERROR_FILE_NOT_FOUND = 2
_WAIT_TIMEOUT = 258
_CHUNK = 65536
_OUTPUT_TIMEOUT = 3.0
_PIPE_EOF = {38, 109, 232, 233}  # HANDLE_EOF, BROKEN_PIPE, NO_DATA, PIPE_NOT_CONNECTED
_BOOT_ID_KEY = r'SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management\PrefetchParameters'


class _SecurityAttributes(C.Structure):
    _fields_ = [('length', W.DWORD), ('descriptor', W.LPVOID), ('inherit', W.BOOL)]


class _StartupInfo(C.Structure):
    _fields_ = [
        ('size', W.DWORD), ('reserved', W.LPWSTR), ('desktop', W.LPWSTR),
        ('title', W.LPWSTR), ('x', W.DWORD), ('y', W.DWORD), ('xsize', W.DWORD),
        ('ysize', W.DWORD), ('xchars', W.DWORD), ('ychars', W.DWORD),
        ('fill', W.DWORD), ('flags', W.DWORD), ('show_window', W.WORD),
        ('reserved_size', W.WORD), ('reserved_bytes', W.LPVOID),
        ('stdin', W.HANDLE), ('stdout', W.HANDLE), ('stderr', W.HANDLE),
    ]


class _StartupInfoEx(C.Structure):
    _fields_ = [('startup', _StartupInfo), ('attributes', W.LPVOID)]


class _ProcessInfo(C.Structure):
    _fields_ = [('process', W.HANDLE), ('thread', W.HANDLE),
                ('pid', W.DWORD), ('tid', W.DWORD)]


class _BasicLimits(C.Structure):
    # Windows uses 8-byte struct alignment for LARGE_INTEGER, including on x86.
    _fields_ = [
        ('process_time', C.c_int64), ('job_time', C.c_int64), ('flags', W.DWORD),
        ('min_working_set', C.c_size_t), ('max_working_set', C.c_size_t),
        ('active_process_limit', W.DWORD), ('affinity', _DWORD_PTR),
        ('priority', W.DWORD), ('scheduling', W.DWORD),
    ]


class _ExtendedLimits(C.Structure):
    _fields_ = [
        ('basic', _BasicLimits), ('io_counters', C.c_uint64 * 6),
        ('process_memory', C.c_size_t), ('job_memory', C.c_size_t),
        ('peak_process_memory', C.c_size_t), ('peak_job_memory', C.c_size_t),
    ]


class _Accounting(C.Structure):
    _fields_ = [
        ('times', C.c_int64 * 4), ('page_faults', W.DWORD), ('total', W.DWORD),
        ('active', W.DWORD), ('terminated', W.DWORD),
    ]


class _WtsSessionInfo(C.Structure):
    _fields_ = [
        ('session_id', W.DWORD), ('win_station_name', W.LPWSTR), ('state', C.c_int),
    ]


_api = None
_wts = None
winreg = None
if os.name == 'nt':
    import _winapi
    import winreg

    _api = C.WinDLL('kernel32', use_last_error=True)
    _wts = C.WinDLL('wtsapi32', use_last_error=True)
    _ptr = C.POINTER

    def _bind(name, result, *args):
        fn = getattr(_api, name)
        fn.restype = result
        fn.argtypes = args

    _bind('CreateJobObjectW', W.HANDLE, _ptr(_SecurityAttributes), W.LPCWSTR)
    _bind('OpenJobObjectW', W.HANDLE, W.DWORD, W.BOOL, W.LPCWSTR)
    _bind('ProcessIdToSessionId', W.BOOL, W.DWORD, _ptr(W.DWORD))
    _bind('SetInformationJobObject', W.BOOL, W.HANDLE, C.c_int, W.LPVOID, W.DWORD)
    _bind('QueryInformationJobObject', W.BOOL, W.HANDLE, C.c_int, W.LPVOID, W.DWORD,
          _ptr(W.DWORD))
    _bind('TerminateJobObject', W.BOOL, W.HANDLE, W.UINT)
    _bind('IsProcessInJob', W.BOOL, W.HANDLE, W.HANDLE, _ptr(W.BOOL))
    _bind('CreateProcessW', W.BOOL, W.LPCWSTR, W.LPWSTR, _ptr(_SecurityAttributes),
          _ptr(_SecurityAttributes), W.BOOL, W.DWORD, W.LPVOID, W.LPCWSTR,
          _ptr(_StartupInfoEx), _ptr(_ProcessInfo))
    _bind('InitializeProcThreadAttributeList', W.BOOL, W.LPVOID, W.DWORD, W.DWORD,
          _ptr(C.c_size_t))
    _bind('UpdateProcThreadAttribute', W.BOOL, W.LPVOID, W.DWORD, _DWORD_PTR, W.LPVOID,
          C.c_size_t, W.LPVOID, _ptr(C.c_size_t))
    _bind('DeleteProcThreadAttributeList', None, W.LPVOID)
    _bind('CloseHandle', W.BOOL, W.HANDLE)
    _bind('SetHandleInformation', W.BOOL, W.HANDLE, W.DWORD, W.DWORD)
    _bind('WaitForSingleObject', W.DWORD, W.HANDLE, W.DWORD)
    _bind('GetExitCodeProcess', W.BOOL, W.HANDLE, _ptr(W.DWORD))
    _bind('ResumeThread', W.DWORD, W.HANDLE)
    _bind('TerminateProcess', W.BOOL, W.HANDLE, W.UINT)

    _wts.WTSEnumerateSessionsW.restype = W.BOOL
    _wts.WTSEnumerateSessionsW.argtypes = (
        W.HANDLE, W.DWORD, W.DWORD, _ptr(_ptr(_WtsSessionInfo)), _ptr(W.DWORD),
    )
    _wts.WTSFreeMemory.restype = None
    _wts.WTSFreeMemory.argtypes = (W.LPVOID,)


def _windows():
    if _api is None:
        raise JobError('WINDOWS_UNAVAILABLE')


def _check(result, code):
    if not result:
        raise JobError(code, C.get_last_error())
    return result


def new_job_name() -> str:
    return f'Local\\coding-team-{uuid.uuid4().hex}'


def current_session_id() -> int:
    _windows()
    session = W.DWORD()
    _check(_api.ProcessIdToSessionId(os.getpid(), C.byref(session)), 'JOB_SESSION_UNAVAILABLE')
    return session.value


def boot_id() -> int | None:
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _BOOT_ID_KEY, 0, winreg.KEY_READ) as key:
            value, kind = winreg.QueryValueEx(key, 'BootId')
    except OSError:
        return None
    return value if kind == winreg.REG_DWORD and type(value) is int and value >= 0 else None


def session_exists(session_id: int) -> bool:
    _windows()
    if _wts is None:
        raise JobError('WINDOWS_UNAVAILABLE')
    if type(session_id) is not int or session_id < 0:
        return False
    info = C.POINTER(_WtsSessionInfo)()
    count = W.DWORD()
    C.set_last_error(0)
    try:
        _check(_wts.WTSEnumerateSessionsW(None, 0, 1, C.byref(info), C.byref(count)),
               'JOB_SESSION_UNAVAILABLE')
        return any(info[index].session_id == session_id for index in range(count.value))
    finally:
        if info:
            _wts.WTSFreeMemory(info)


def query_job_stopped(job_name: str) -> bool:
    _windows()
    C.set_last_error(0)
    job = _api.OpenJobObjectW(_JOB_OBJECT_QUERY, False, job_name)
    if not job:
        # With KILL_ON_JOB_CLOSE, Windows destroys the job after its processes
        # terminate. The caller holds the run lock and has checked the session.
        return C.get_last_error() == _ERROR_FILE_NOT_FOUND
    try:
        return _accounting(job).active == 0
    finally:
        _check(_api.CloseHandle(job), 'JOB_CLOSE_FAILED')


def _wait(handle, timeout, code):
    status = _api.WaitForSingleObject(handle, timeout)
    if status == 0:
        return True
    if status == _WAIT_TIMEOUT:
        return False
    raise JobError(code, C.get_last_error())


def _query(job, kind, result):
    _check(_api.QueryInformationJobObject(job, kind, C.byref(result), C.sizeof(result), None),
           'JOB_QUERY_FAILED')
    return result


def _accounting(job):
    return _query(job, _JOB_BASIC_ACCOUNTING, _Accounting())


def _is_member(process, job):
    member = W.BOOL()
    _check(_api.IsProcessInJob(process, job, C.byref(member)), 'JOB_ASSIGNMENT_FAILED')
    return bool(member.value)


def _terminate(job):
    _check(_api.TerminateJobObject(job, 1), 'JOB_TERMINATE_FAILED')


def _new_pipe(parent_cleanup, child_cleanup, *, input_pipe):
    address = rf'\\.\pipe\coding-team-{uuid.uuid4().hex}'
    direction = 2 if input_pipe else _winapi.PIPE_ACCESS_INBOUND  # PIPE_ACCESS_OUTBOUND
    mode = direction | _winapi.FILE_FLAG_FIRST_PIPE_INSTANCE | _winapi.FILE_FLAG_OVERLAPPED
    access = _winapi.GENERIC_READ if input_pipe else _winapi.GENERIC_WRITE
    # PIPE_REJECT_REMOTE_CLIENTS with a single overlapped server and synchronous client.
    parent = _winapi.CreateNamedPipe(address, mode, 0x8, 1, _CHUNK, _CHUNK, 0, _winapi.NULL)
    parent_cleanup.callback(_api.CloseHandle, parent)
    child = _winapi.CreateFile(address, access, 0, _winapi.NULL, _winapi.OPEN_EXISTING, 0, _winapi.NULL)
    child_cleanup.callback(_api.CloseHandle, child)
    connection = _winapi.ConnectNamedPipe(parent, overlapped=True)
    connection.GetOverlappedResult(True)
    _check(_api.SetHandleInformation(child, 1, 1), 'PIPE_IO_FAILED')  # HANDLE_FLAG_INHERIT
    return parent, child


def _prepare_attributes(stack, job_handles, child_handles):
    size = C.c_size_t()
    _api.InitializeProcThreadAttributeList(None, 2, 0, C.byref(size))
    if not size.value:
        raise JobError('JOB_ASSIGNMENT_FAILED', C.get_last_error())
    storage = C.create_string_buffer(size.value)
    _check(_api.InitializeProcThreadAttributeList(storage, 2, 0, C.byref(size)),
           'JOB_ASSIGNMENT_FAILED')
    stack.callback(_api.DeleteProcThreadAttributeList, storage)
    # ProcThreadAttributeValue(13/2, FALSE, TRUE, FALSE) in WinBase.h.
    for attribute, handles in ((0x2000D, job_handles), (0x20002, child_handles)):
        _check(_api.UpdateProcThreadAttribute(storage, 0, attribute, handles,
                                              C.sizeof(handles), None, None),
               'JOB_ASSIGNMENT_FAILED')
    return storage


def _environment_block(env):
    lines = []
    names = set()
    for key in sorted(env, key=str.upper):
        value = env[key]
        if not key or '=' in key or '\0' in key or '\0' in value or key.upper() in names:
            raise JobError('PROCESS_CREATE_FAILED')
        names.add(key.upper())
        lines.append(f'{key}={value}')
    return C.create_unicode_buffer('\0'.join(lines) + '\0\0')


class _Pipe:
    def __init__(self, handle, *, payload=None, limit=0, line_filter=None, tail=False):
        self.handle = handle
        self.payload = payload
        self.offset = 0
        self.limit = limit
        self.line_filter = line_filter
        self.tail = tail
        self.output = bytearray()
        self.overflow = False
        self.pending = None
        self._partial = bytearray()

    def _apply_filter(self, line):
        try:
            filtered = self.line_filter(line)
        except Exception:
            return line
        return filtered if isinstance(filtered, (bytes, bytearray, memoryview)) else line

    def _append_limited(self, chunk):
        if self.overflow:
            return
        remaining = self.limit - len(self.output)
        if len(chunk) > remaining:
            self.overflow = True
            if remaining > 0:
                self.output.extend(chunk[:remaining])
        else:
            self.output.extend(chunk)

    def _append_tail(self, data):
        if self.limit <= 0:
            return
        if len(data) >= self.limit:
            self.output[:] = data[-self.limit:]
            return
        excess = len(self.output) + len(data) - self.limit
        if excess > 0:
            del self.output[:excess]
        self.output.extend(data)

    def _feed_filtered(self, data):
        if self.overflow:
            return
        raw = bytes(data)
        # One event may exceed the cap before compaction shrinks it; bound every raw line at 4x.
        raw_limit = 4 * self.limit
        start = 0
        while not self.overflow:
            nl = raw.find(b'\n', start)
            if nl == -1:
                tail = raw[start:]
                if tail:
                    if len(self._partial) + len(tail) > raw_limit:
                        self._partial.clear()
                        self.overflow = True
                    else:
                        self._partial.extend(tail)
                break
            segment = raw[start:nl + 1]
            start = nl + 1
            if len(self._partial) + len(segment) > raw_limit:
                self._partial.clear()
                self.overflow = True
                break
            if self._partial:
                self._partial.extend(segment)
                line = bytes(self._partial)
                self._partial.clear()
            else:
                line = segment
            self._append_limited(self._apply_filter(line))

    def _feed(self, data):
        if self.tail:
            self._append_tail(data)
        elif self.line_filter is not None:
            self._feed_filtered(data)
        else:
            self._append_limited(data)

    def _finish(self):
        if self.line_filter is not None and self._partial and not self.overflow:
            line = bytes(self._partial)
            self._partial.clear()
            self._append_limited(self._apply_filter(line))
        else:
            self._partial.clear()
        self.close()

    def close(self):
        if self.handle is None:
            return
        try:
            if self.pending is not None:
                self.pending.cancel()
                self.pending.GetOverlappedResult(True)
        except OSError as exc:
            if exc.winerror not in _PIPE_EOF | {995}:  # ERROR_OPERATION_ABORTED
                raise
        finally:
            _api.CloseHandle(self.handle)
            self.handle = None
            self.pending = None

    def advance(self):
        # One outstanding request per stream. Never wait for the child in this loop.
        if self.handle is None:
            return False
        try:
            if self.pending is None:
                if self.payload is None:
                    self.pending, _ = _winapi.ReadFile(self.handle, _CHUNK, overlapped=True)
                elif self.offset < len(self.payload):
                    chunk = self.payload[self.offset:self.offset + _CHUNK]
                    self.pending, _ = _winapi.WriteFile(self.handle, chunk, overlapped=True)
                else:
                    self.close()  # EOF for the CLI after exactly the requested payload
                    return True
            transferred, error = self.pending.GetOverlappedResult(False)
            if error == 996:  # ERROR_IO_INCOMPLETE
                return False
            if error:
                raise C.WinError(error)
            if self.payload is None:
                if not transferred:
                    self._finish()
                    return True
                self._feed(self.pending.getbuffer()[:transferred])
                self.pending = None
                return True
            self.offset += transferred
            self.pending = None
            return bool(transferred)
        except OSError as exc:
            if exc.winerror not in _PIPE_EOF:
                raise
            self._finish()
            return True


class _Capture:
    def __init__(self, stdin, stdout, stderr, payload, *, stdout_limit, stderr_limit, stdout_filter=None):
        self.stdin = _Pipe(stdin, payload=payload)
        self.stdout = _Pipe(stdout, limit=stdout_limit, line_filter=stdout_filter)
        self.stderr = _Pipe(stderr, limit=stderr_limit, tail=True)
        self.pipes = self.stdin, self.stdout, self.stderr
        self.stop = threading.Event()
        self.done = threading.Event()
        self.error = None
        self.thread = None

    @property
    def overflow(self):
        return self.stdout.overflow

    def start(self):
        thread = threading.Thread(target=self._run, name='coding-team-pipes', daemon=True)
        thread.start()
        self.thread = thread

    def _run(self):
        try:
            while not self.stop.is_set() and any(pipe.handle is not None for pipe in self.pipes):
                progressed = False
                for pipe in self.pipes:
                    if pipe.advance():
                        progressed = True
                if not progressed:
                    self.stop.wait(.002)
        except OSError as exc:
            self.error = JobError('PIPE_IO_FAILED', exc.winerror)
        finally:
            self._close_pipes()
            self.done.set()

    def _close_pipes(self):
        for pipe in self.pipes:
            try:
                pipe.close()
            except OSError as exc:
                if exc.winerror not in _PIPE_EOF | {995}:
                    self.error = JobError('PIPE_IO_FAILED', exc.winerror)

    def close(self):
        self.stop.set()
        if self.thread is None:
            self._close_pipes()
        else:
            self.thread.join(_OUTPUT_TIMEOUT)
            if self.thread.is_alive():
                raise JobError('PIPE_IO_FAILED')


class JobHandle:
    """Runner-owned handles. Call lifecycle methods from one supervisor thread."""

    def __init__(self, job, process, thread, capture):
        self._job = job
        self._process = process
        self._thread = thread
        self._capture = capture
        self._stopping = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def resume(self) -> None:
        if self._thread is None or self._stopping:
            raise JobError('PROCESS_RESUME_FAILED')
        try:
            self._capture.start()
            previous = _api.ResumeThread(self._thread)
            if previous != 1:
                error = C.get_last_error() if previous == 0xFFFFFFFF else None
                raise JobError('PROCESS_RESUME_FAILED', error)
        except (JobError, RuntimeError) as exc:
            self.terminate()
            if isinstance(exc, JobError):
                raise
            raise JobError('PROCESS_RESUME_FAILED') from exc
        finally:
            _api.CloseHandle(self._thread)
            self._thread = None

    def poll(self) -> JobState:
        if self._job is None:
            raise JobError('JOB_QUERY_FAILED')
        exit_code = None
        if _wait(self._process, 0, 'JOB_QUERY_FAILED'):
            code = W.DWORD()
            _check(_api.GetExitCodeProcess(self._process, C.byref(code)), 'JOB_QUERY_FAILED')
            exit_code = code.value
        active = _accounting(self._job).active
        return JobState(exit_code, active, self._capture.overflow)

    def terminate(self) -> None:
        if self._job is None:
            raise JobError('JOB_TERMINATE_FAILED')
        self._stopping = True
        _terminate(self._job)

    def get_output(self) -> CapturedOutput:
        state = self.poll()
        if state.active_processes or state.root_exit_code is None:
            raise JobError('OUTPUT_NOT_READY')
        if self._capture.thread is None:
            return CapturedOutput(state.root_exit_code, b'', b'', False)
        if not self._capture.done.wait(_OUTPUT_TIMEOUT):
            raise JobError('PIPE_IO_FAILED')
        if self._capture.error is not None:
            raise self._capture.error
        return CapturedOutput(state.root_exit_code, bytes(self._capture.stdout.output),
                              bytes(self._capture.stderr.output), self._capture.overflow)

    def close(self) -> None:
        if self._job is None:
            return
        # Terminate even if a trusted observer still holds the named job open.
        # Last-handle close remains the fallback and the supervisor-crash path.
        try:
            if _accounting(self._job).active:
                self.terminate()
            deadline = time.monotonic() + _OUTPUT_TIMEOUT
            while _accounting(self._job).active and time.monotonic() < deadline:
                time.sleep(.01)
        finally:
            _api.CloseHandle(self._job)
            self._job = None
            if self._thread is not None:
                _api.CloseHandle(self._thread)
                self._thread = None
            try:
                _wait(self._process, 1000, 'JOB_QUERY_FAILED')
            finally:
                _api.CloseHandle(self._process)
                self._capture.close()


def spawn_suspended(
    launch: LaunchSpec,
    *,
    job_name: str | None = None,
    stdout_limit: int,
    stderr_limit: int,
    stdout_filter: Callable[[bytes], bytes] | None = None,
) -> JobHandle:
    _windows()
    if stdout_filter is None:
        stdout_filter = getattr(launch, 'stdout_filter', None)
    if (isinstance(stdout_limit, bool) or not isinstance(stdout_limit, int) or stdout_limit < 0
            or isinstance(stderr_limit, bool) or not isinstance(stderr_limit, int) or stderr_limit < 0
            or (stdout_filter is not None and not callable(stdout_filter))):
        raise JobError('PROCESS_CREATE_FAILED')
    if job_name is None:
        job_name = new_job_name()
    if not launch.executable.is_absolute() or not launch.cwd.is_absolute():
        raise JobError('PROCESS_CREATE_FAILED')
    executable = str(launch.executable)
    cwd = str(launch.cwd)
    argv = (executable, *launch.args)
    if any('\0' in value for value in (*argv, cwd)):
        raise JobError('PROCESS_CREATE_FAILED')
    command = C.create_unicode_buffer(subprocess.list2cmdline(argv))
    environment = _environment_block(launch.env)

    with ExitStack() as job_cleanup:
        C.set_last_error(0)
        job = _check(_api.CreateJobObjectW(None, job_name), 'JOB_CREATE_FAILED')
        last_error = C.get_last_error()
        job_cleanup.callback(_api.CloseHandle, job)
        if last_error == 183:  # ERROR_ALREADY_EXISTS: never change another job's limits.
            raise JobError('JOB_CREATE_FAILED', last_error)
        limits = _ExtendedLimits()
        limits.basic.flags = _KILL_ON_JOB_CLOSE
        _check(_api.SetInformationJobObject(job, _JOB_EXTENDED_LIMITS, C.byref(limits),
                                           C.sizeof(limits)), 'JOB_ASSIGNMENT_FAILED')

        with ExitStack() as temporary:
            try:
                stdin, child_in = _new_pipe(job_cleanup, temporary, input_pipe=True)
                stdout, child_out = _new_pipe(job_cleanup, temporary, input_pipe=False)
                stderr, child_err = _new_pipe(job_cleanup, temporary, input_pipe=False)
            except OSError as exc:
                raise JobError('PIPE_IO_FAILED', exc.winerror) from None
            startup = _StartupInfoEx()
            startup.startup.size = C.sizeof(startup)
            startup.startup.flags = 0x0100  # STARTF_USESTDHANDLES
            startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = (
                child_in, child_out, child_err)
            job_handles = (W.HANDLE * 1)(job)
            child_handles = (W.HANDLE * 3)(child_in, child_out, child_err)
            attributes = _prepare_attributes(temporary, job_handles, child_handles)
            startup.attributes = C.addressof(attributes)
            info = _ProcessInfo()
            # EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW |
            # CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED.
            flags = 0x00080000 | 0x08000000 | 0x00000400 | 0x00000004
            _check(_api.CreateProcessW(executable, command, None, None, True, flags, environment,
                                       cwd, C.byref(startup), C.byref(info)), 'PROCESS_CREATE_FAILED')
            job_cleanup.callback(_api.CloseHandle, info.process)
            job_cleanup.callback(_api.CloseHandle, info.thread)
            # Only on setup failure, use the exact new process handle while it is
            # still suspended. This also covers contradictory membership results.
            job_cleanup.callback(_api.TerminateProcess, info.process, 1)
        if not _is_member(info.process, job):
            raise JobError('JOB_ASSIGNMENT_FAILED')
        capture = _Capture(
            stdin,
            stdout,
            stderr,
            launch.stdin_bytes,
            stdout_limit=stdout_limit,
            stderr_limit=stderr_limit,
            stdout_filter=stdout_filter,
        )
        handle = JobHandle(job, info.process, info.thread, capture)
        job_cleanup.pop_all()
        return handle
