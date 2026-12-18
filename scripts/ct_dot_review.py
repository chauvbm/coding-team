"""Dot batch transport for the Coding Team controller on Windows."""

import json
from queue import Empty, Full, Queue
import re
import sys
from threading import Event, Thread
from time import monotonic


BATCH_ROWS, BATCH_COLUMNS = 100, 720
BATCH_REPLAY_ROWS, BATCH_REPLAY_COLUMNS = 240, 1200
BATCH_COMPOSER_TIMEOUT = 180
SHIFT_ENTER = '\x1b[13;2u'
BACKSPACE = '\x1b[8;14;8;1;0;1_\x1b[8;14;8;0;0;1_'
SPEAKER = re.compile(r'\s*\d{1,2}:\d{2}\s+(\S+)\s*│(.*)')
CONTINUATION = re.compile(r'\s*│(.*)')
DOT_STATUS = re.compile(r'\bDot · (idle|working) · .*ctrl\+c to close\s*$')
READ_RECEIPT = re.compile(r'Read \d{1,2}:\d{2}(?: [AP]M)?')
UNSAFE_INPUT = re.compile(r'[\x00-\x09\x0b-\x1f\x7f-\x9f]')


class ReviewError(Exception):
    """An expected failure without the terminal transcript."""

    def __init__(self, message, *, reason=None):
        super().__init__(message)
        self.reason = reason


def batch_from_screen(rows, request_id, *, batch_id=None):
    """Read one framed reply and count the visible Dot messages after our request."""
    begin, end = f'BEGIN_{request_id}', f'END_{request_id}'
    messages = []
    message = None
    for row in rows:
        if header := SPEAKER.fullmatch(row):
            message = [header[2].removeprefix(' ').rstrip(' ')]
            messages.append((header[1], message))
        elif message is not None and (continued := CONTINUATION.fullmatch(row)):
            message.append(continued[1].removeprefix(' ').rstrip(' '))
        else:
            message = None

    request_markers = [i for i, (sender, lines) in enumerate(messages)
                       if sender == 'you' and any(begin in line for line in lines)]
    if not request_markers and batch_id is not None:
        batch_field = re.compile(r'"batch_id"\s*:\s*' + re.escape(json.dumps(batch_id, ensure_ascii=False)))
        request_markers = [i for i, (sender, lines) in enumerate(messages)
                           if sender == 'you' and any(batch_field.search(line) for line in lines)]
    request_index = request_markers[0] if len(request_markers) == 1 else None
    anchored = False
    dot_messages_after_request = 0
    newest_reply = None
    for i, (sender, lines) in enumerate(messages):
        if sender == 'you':
            anchored = i == request_index
            dot_messages_after_request = 0
        elif sender == 'dot':
            if anchored:
                dot_messages_after_request += 1
            if (len(lines) >= 3 and lines[0] == begin and lines[-1] == end
                    and lines.count(begin) == lines.count(end) == 1):
                body = '\n'.join(lines[1:-1]).strip()
                if body:
                    newest_reply = body, anchored
    if newest_reply is None:
        return None
    body, covers_request = newest_reply
    covers_request = covers_request and anchored
    request_end_on_own_line = None
    if covers_request:
        request_lines = messages[request_index][1]
        # The terminal renders its read receipt after the user's message body.
        if len(request_lines) > 1 and READ_RECEIPT.fullmatch(request_lines[-1]):
            request_lines = request_lines[:-1]
        request_end_on_own_line = request_lines[-1] == end
    return body, {
        'request_visible_in_terminal': covers_request,
        'request_end_on_own_line_observed': request_end_on_own_line,
        'dot_messages_visible_after_request': dot_messages_after_request if covers_request else None,
        'only_final_message_observed': dot_messages_after_request == 1 if covers_request else None,
    }


def _dot_status(rows):
    for row in reversed(rows):
        if '│' not in row and (status := DOT_STATUS.search(row)):
            return status[1]
    return None


def _composer_start(rows):
    return next((index for index in range(len(rows) - 1, -1, -1)
                 if rows[index].startswith('›') and '│' not in rows[index]), None)


def _composer_has_separate_line(rows, text, *, cursor_row=None):
    start = _composer_start(rows)
    if start is None:
        return False
    if cursor_row is not None:
        return cursor_row > start and rows[cursor_row].rstrip() == f'  {text}'
    return any(row.rstrip() == f'  {text}' for row in rows[start + 1:])


class Terminal:
    def __init__(self, process, screen, stream):
        self.process = process
        self.screen = screen
        self.stream = stream
        self.output = Queue(maxsize=128)
        self.stopped = Event()
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _enqueue(self, data):
        while not self.stopped.is_set():
            try:
                self.output.put(data, timeout=0.1)
                return
            except Full:
                continue

    def _read(self):
        try:
            while not self.stopped.is_set():
                data = self.process.read(4096)
                if data:
                    self._enqueue(data)
        except (EOFError, OSError, RuntimeError):
            pass
        finally:
            self._enqueue(None)

    def wait(self, predicate, deadline, stage):
        while (remaining := deadline - monotonic()) > 0:
            try:
                data = self.output.get(timeout=remaining)
            except Empty:
                break
            if data is None:
                raise ReviewError(f'Codex CLI exited while {stage}')
            try:
                self.stream.feed(data)
            except (OSError, RuntimeError, ValueError):
                raise ReviewError(f'could not read Codex CLI output while {stage}') from None
            if result := predicate(self.screen.display):
                return result
        raise ReviewError(f'timed out while {stage}')

    def close(self):
        self.stopped.set()
        self.process.close(force=True)


def _write(process, data):
    try:
        process.write(data)
    except (EOFError, OSError, RuntimeError, ValueError):
        raise ReviewError('could not write to the local Codex CLI') from None


def dispatch(executable, prompt, request_id, timeout, response, *, workspace, env,
             batch_id, reconcile=False, authorize_send):
    """Return the raw framed batch reply. The controller owns validation and delivery state."""
    if sys.platform != 'win32':
        raise ReviewError('the Dot terminal transport requires Windows')
    end = f'END_{request_id}'
    if not reconcile:
        if not isinstance(prompt, str) or UNSAFE_INPUT.search(prompt):
            raise ReviewError('the Dot prompt contains invalid terminal input')
        lines = prompt.rstrip('\n').split('\n')
        if len(lines) < 2 or lines[-1] != end:
            raise ReviewError('the Dot prompt must end with the standalone request marker')
    try:
        from pyte import Screen, Stream
        from winpty import PtyProcess
    except (ImportError, OSError):
        raise ReviewError('the Dot terminal transport needs pywinpty 3.1.1 and pyte 0.8.2') from None

    deadline = monotonic() + timeout
    rows, columns = (BATCH_REPLAY_ROWS, BATCH_REPLAY_COLUMNS) if reconcile else (BATCH_ROWS, BATCH_COLUMNS)
    # Spawn the official CLI in a terminal owned by this turn.
    try:
        process = PtyProcess.spawn(
            [str(executable), '--no-daemon', '--enable', 'tui_dots', '--no-alt-screen',
             '-c', 'tui.disable_paste_burst=true',
             '--sandbox', 'read-only',
             '--ask-for-approval', 'never'],
            cwd=str(workspace), env={**env, 'TERM': 'xterm-256color'}, dimensions=(rows, columns),
        )
    except (EOFError, OSError, RuntimeError, ValueError):
        raise ReviewError('could not start the local Codex CLI') from None
    terminal = None
    try:
        class RespondingScreen(Screen):
            def write_process_input(self, data):
                try:
                    process.write(data)
                except EOFError:
                    pass  # The reader will report the closed terminal.

        try:
            screen = RespondingScreen(columns, rows)
            terminal = Terminal(process, screen, Stream(screen))
        except (OSError, RuntimeError, ValueError):
            raise ReviewError('could not initialize the Dot terminal') from None
        terminal.wait(lambda rows: screen.title != 'Your Dot'
                      and any('Ask Codex to do anything' in row for row in rows),
                      deadline, 'opening the Codex prompt')
        _write(process, '/dot')

        def local_command(visible):
            start = _composer_start(visible)
            return (screen.title != 'Your Dot' and start is not None and screen.cursor.y == start
                    and visible[start].removeprefix('›').strip() == '/dot')

        terminal.wait(local_command, deadline, 'entering the Dot command')
        _write(process, '\r')  # Open the local /dot view.

        def require_trusted_workspace(visible):
            if screen.title != 'Your Dot' and any('Trust this folder?' in row for row in visible):
                raise ReviewError('Codex requires a workspace trust decision', reason='DOT_WORKSPACE_NOT_TRUSTED')

        def completed(visible):
            require_trusted_workspace(visible)
            # The room can show the END frame without its aggregate footer.
            if (screen.title == 'Your Dot' and _dot_status(visible) != 'working'
                    and (framed := batch_from_screen(visible, request_id, batch_id=batch_id))):
                body, response['room_observation'] = framed
                return body
            return None

        if reconcile:
            return terminal.wait(completed, deadline, 'reading the previous Dot batch reply')

        def opening_composer(visible):
            require_trusted_workspace(visible)
            start = _composer_start(visible)
            if (screen.title == 'Your Dot' and _dot_status(visible) != 'working' and start is not None
                    and screen.cursor.y == start and screen.cursor.x == 2):
                return visible[start]
            return None

        empty_prompt = terminal.wait(opening_composer, deadline, 'opening the Dot room')
        # ConPTY drops pasted LF. Confirm Shift+Enter and remove the test draft before composing.
        _write(process, SHIFT_ENTER)
        line_check = 'DOT-LINE-CHECK'
        _write(process, line_check)
        terminal.wait(lambda rows: _composer_has_separate_line(rows, line_check),
                      min(deadline, monotonic() + 10), 'verifying the Dot multiline key')
        _write(process, BACKSPACE * (len(line_check) + 1))
        terminal.wait(lambda rows: opening_composer(rows) == empty_prompt,
                      min(deadline, monotonic() + 10), 'clearing the Dot multiline key check')
        _write(process, SHIFT_ENTER.join(lines))

        def composed(visible):
            # A long draft can push the footer out of view while the composer still has focus.
            return (screen.title == 'Your Dot' and _dot_status(visible) != 'working'
                    and screen.cursor.x == 2 + len(end)
                    and _composer_has_separate_line(visible, end, cursor_row=screen.cursor.y))

        terminal.wait(composed, min(deadline, monotonic() + BATCH_COMPOSER_TIMEOUT), 'composing the Dot request')
        response['request_end_on_own_line_in_composer'] = True
        with authorize_send():
            response['delivery'] = 'unknown'
            _write(process, '\r')

        return terminal.wait(completed, deadline, 'waiting for the framed Dot reply')
    finally:
        try:
            if terminal is None:
                process.close(force=True)
            else:
                terminal.close()
        except (EOFError, OSError, RuntimeError, ValueError):
            response['cleanup'] = 'unconfirmed'
