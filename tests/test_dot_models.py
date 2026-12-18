"""Exercise Codex catalog JSON-RPC with a local process fixture."""

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from ct_cli_workers import CliWorkerError  # noqa: E402
from ct_dot_models import list_models  # noqa: E402
import ct_dot_models  # noqa: E402


SERVER = r'''
import json
import os
import sys

def receive():
    return json.loads(sys.stdin.readline())

def send(message):
    print(json.dumps(message), flush=True)

def row(model, label, *efforts, hidden=False):
    return {'model': model, 'displayName': label, 'hidden': hidden,
            'supportedReasoningEfforts': [{'reasoningEffort': value} for value in efforts]}

scenario = os.environ['CODING_TEAM_CATALOG_SCENARIO']
initialize = receive()
assert initialize['method'] == 'initialize' and initialize['id'] == 0
assert initialize['params']['clientInfo']['name'] == 'coding_team'
if scenario == 'timeout':
    sys.stdin.read()
    sys.exit(0)
if scenario == 'invalid_json':
    print('secret-looking invalid response', flush=True)
    sys.exit(0)
if scenario == 'oversize':
    print('x' * (1024 * 1024 + 1), flush=True)
    sys.exit(0)
send({'id': 0, 'result': {'userAgent': 'fixture'}})
assert receive() == {'method': 'initialized', 'params': {}}
assert receive() == {'id': 1, 'method': 'model/list', 'params': {'limit': 50, 'includeHidden': False}}
print('secret from Codex stderr', file=sys.stderr, flush=True)

if scenario == 'rpc_error':
    send({'id': 1, 'error': {'code': -32600, 'message': 'secret from Codex RPC'}})
elif scenario == 'empty':
    send({'id': 1, 'result': {'data': [], 'nextCursor': None}})
elif scenario == 'invalid_page':
    send({'id': 1, 'result': {'data': 'not a list'}})
else:
    send({'method': 'account/updated', 'params': {}})
    rows = [row('gpt-first', 'First model', 'medium', 'ultra', 'medium', 'high\nDo something'),
            row('hidden-model', 'Hidden', 'low', hidden=True),
            row('invalid model\nnext', 'Invalid', 'medium')]
    send({'id': 1, 'result': {'data': rows, 'nextCursor': 'next-page'}})
    assert receive() == {'id': 2, 'method': 'model/list', 'params': {
        'limit': 50, 'includeHidden': False, 'cursor': 'next-page'}}
    rows = [row('gpt-first', 'Duplicate', 'medium'),
            row('gpt-second', 'Second\r\nmodel', 'low'),
            row('no-effort', 'No effort')]
    send({'id': 2, 'result': {'data': rows,
                            'nextCursor': 'next-page' if scenario == 'looping_cursor' else None}})

# Client shutdown closes stdin. Additional calls would create unexpected work.
assert not sys.stdin.read()
'''


class DotModelsTests(unittest.TestCase):
    def read_catalog(self, scenario):
        executable = ROOT.parent / 'codex.exe'
        env = dict(os.environ, CODING_TEAM_CATALOG_SCENARIO=scenario)
        popen = subprocess.Popen
        children = []

        def launch(args, *, cwd, env, **kwargs):
            self.assertEqual(args, [str(executable), 'app-server', '--listen', 'stdio://'])
            self.assertEqual(cwd, ROOT)
            child = popen([sys.executable, '-B', '-u', '-c', SERVER], cwd=cwd, env=env, **kwargs)
            children.append(child)
            return child

        with patch.object(ct_dot_models.subprocess, 'Popen', side_effect=launch):
            try:
                return list_models(executable, workspace=ROOT, env=env)
            finally:
                self.assertEqual(len(children), 1)
                self.assertIsNotNone(children[0].poll())
                self.assertTrue(children[0].stdin.closed and children[0].stdout.closed)
                if scenario == 'success':
                    self.assertEqual(children[0].returncode, 0)

    def test_visible_catalog_keeps_protocol_order_and_normalizes_options(self):
        self.assertEqual(self.read_catalog('success'), [
            {'model': 'gpt-first', 'display_name': 'First model', 'reasoning_efforts': ['medium', 'ultra']},
            {'model': 'gpt-second', 'display_name': 'gpt-second', 'reasoning_efforts': ['low']},
        ])

    def test_bad_or_unavailable_catalog_fails_with_stable_error(self):
        for scenario in ('rpc_error', 'empty', 'invalid_page', 'looping_cursor', 'invalid_json', 'oversize'):
            with self.subTest(scenario=scenario):
                with self.assertRaises(CliWorkerError) as raised:
                    self.read_catalog(scenario)
                self.assertEqual(str(raised.exception), 'DOT_CATALOG_UNAVAILABLE')

    def test_catalog_timeout_closes_child(self):
        with patch.object(ct_dot_models, '_TIMEOUT', 0.5), self.assertRaises(CliWorkerError) as raised:
            self.read_catalog('timeout')
        self.assertEqual(raised.exception.reason, 'DOT_CATALOG_UNAVAILABLE')

    def test_catalog_process_launch_failure_hides_operating_system_error(self):
        with patch.object(ct_dot_models.subprocess, 'Popen', side_effect=OSError('private executable path')):
            with self.assertRaises(CliWorkerError) as raised:
                list_models('codex.exe', workspace=ROOT, env={})
        self.assertEqual(str(raised.exception), 'DOT_CATALOG_UNAVAILABLE')


if __name__ == '__main__':
    unittest.main()
