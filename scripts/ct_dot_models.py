"""Read the model picker catalog from the official Codex App Server."""

import json
from queue import Empty, Queue
import subprocess
from threading import Thread

from ct_cli_workers import CliWorkerError
from ct_dot_batch import valid_worker_settings


_MAX_LINE = 1024 * 1024
_MAX_PAGES = 8
_TIMEOUT = 20


def _request(process, method, params, request_id=None):
    data = {'method': method, 'params': params}
    if request_id is not None:
        data['id'] = request_id
    process.stdin.write((json.dumps(data) + '\n').encode('utf-8'))
    process.stdin.flush()
    if request_id is None:
        return None
    for _ in range(128):
        line = process.stdout.readline(_MAX_LINE + 1)
        if len(line) > _MAX_LINE or not line.endswith(b'\n'):
            break
        message = json.loads(line.decode('utf-8'))
        if not isinstance(message, dict):
            break
        if type(message.get('id')) is int and message['id'] == request_id:
            if 'error' in message or not isinstance(message.get('result'), dict):
                break
            return message['result']
    raise CliWorkerError('DOT_CATALOG_UNAVAILABLE')


def _catalog(process):
    def request(method, params, request_id=None):
        return _request(process, method, params, request_id)

    request('initialize', {'clientInfo': {'name': 'coding_team', 'title': 'Coding Team', 'version': '1'}}, 0)
    request('initialized', {})
    cursor = None
    cursors = set()
    models = {}
    for request_id in range(1, _MAX_PAGES + 1):
        params = {'limit': 50, 'includeHidden': False}
        if cursor is not None:
            params['cursor'] = cursor
        result = request('model/list', params, request_id)
        rows = result.get('data')
        if not isinstance(rows, list) or len(rows) > 50:
            break
        for row in rows:
            if not isinstance(row, dict):
                raise CliWorkerError('DOT_CATALOG_UNAVAILABLE')
            model = row.get('model')
            levels = row.get('supportedReasoningEfforts')
            if row.get('hidden') is True or not isinstance(levels, list):
                continue
            efforts = list(dict.fromkeys(level['reasoningEffort'] for level in levels
                                        if isinstance(level, dict)
                                        and valid_worker_settings(model, level.get('reasoningEffort'))))
            if not efforts or model in models:
                continue
            label = row.get('displayName')
            if not isinstance(label, str) or not label.strip() or len(label) > 120 or not label.isprintable():
                label = model
            models[model] = {'model': model, 'display_name': label.strip(), 'reasoning_efforts': efforts}
        cursor = result.get('nextCursor')
        if cursor is None and models:
            return list(models.values())
        if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in cursors:
            break
        cursors.add(cursor)
    raise CliWorkerError('DOT_CATALOG_UNAVAILABLE')


def _exchange(process, results):
    # One thread owns both pipes. The supervisor can time out without waiting
    # for a buffered pipe lock held by an unfinished read or write.
    try:
        with process.stdin, process.stdout:
            models = _catalog(process)
    except (OSError, ValueError, RecursionError):
        models = None
    results.put(models)


def list_models(executable, *, workspace, env):
    """Return visible model/effort candidates using the current Codex profile."""
    try:
        process = subprocess.Popen([str(executable), 'app-server', '--listen', 'stdio://'],
                                   cwd=workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        results = Queue(maxsize=1)
        exchange = Thread(target=_exchange, args=(process, results), daemon=True)
        exchange.start()
        try:
            models = results.get(timeout=_TIMEOUT)
        except Empty:
            process.kill()
            raise
        finally:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
            exchange.join(timeout=1)
    except (OSError, Empty, subprocess.TimeoutExpired):
        raise CliWorkerError('DOT_CATALOG_UNAVAILABLE') from None
    if not models:
        raise CliWorkerError('DOT_CATALOG_UNAVAILABLE')
    return models
