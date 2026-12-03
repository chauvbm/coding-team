"""Provider-neutral, fail-closed headless worker controller.

All phase-one turns reserve their entire canonical workspace, including roles
whose file restrictions are advisory. Prompt/response/raw transport output never
enter the coordination database. A stopped tree and a Leader ack are separate.
"""
from __future__ import annotations

from functools import wraps
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess

import ct_roles
import ct_storage
import ct_worker_models
from ct_cli_process import job_is_stopped, new_job_identity, start as process_start
from ct_platform import chat_id_from_env, target_paths
from ct_cli_worker_state import StateError, Store

PROVIDERS = ('agy', 'claude', 'codex')
# Leader platform -> provider pairs with a verified adapter.
SUPPORTED_PAIRS = frozenset({('codex', 'agy'), ('claude-code', 'agy'), ('claude-code', 'codex')})
# Provider identity of each Leader platform, used to refuse self-pairs.
_LEADER_PROVIDER = {'codex': 'codex', 'claude-code': 'claude', 'antigravity': 'agy'}
_LEADER_NAMES = {'codex': 'Codex', 'claude-code': 'Claude Code', 'antigravity': 'Antigravity'}
COMMAND_PREFIXES = ('/coding-team', '$coding-team')
# Git Bash (MSYS) rewrites a leading '/coding-team' argument to a Windows path such as 'C:/Program Files/Git/coding-team status'.
# The lazy match stops at the first 'coding-team' segment followed by whitespace or end of input, which is the command for a typical Git install path.
_MSYS_COMMAND_PATH = re.compile(r'[A-Za-z]:[\\/](?:[^\\/]*[\\/])*?(?ai:coding-team)(?=\s|$)')
_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', re.ASCII)
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}', re.ASCII)
_DEVICE_NAME = re.compile(r'(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])',
                          re.IGNORECASE)
_RUN_KEYS = {'run_id', 'work_item_id', 'variant', 'prompt', 'model', 'effort', 'network', 'read_paths',
             'write_paths', 'test_paths', 'check_outputs', 'resume_run_id', 'timeout_seconds'}
_REQUIRED = {'run_id', 'work_item_id', 'variant', 'prompt', 'model', 'read_paths', 'write_paths'}
_SCOPE_FIELDS = ('read_paths', 'write_paths', 'test_paths', 'check_outputs')
_STATE_FAILURES = (StateError, sqlite3.Error, OSError, ct_storage.LinkedPathError, json.JSONDecodeError)


class CliWorkerError(ValueError):
    def __init__(self, reason, *, requires_ack=False, run_id=None):
        super().__init__(reason)
        self.reason = reason
        self.requires_ack = requires_ack
        self.run_id = run_id

    def as_dict(self):
        result = {'status': 'ERROR', 'reason': self.reason, 'requires_ack': self.requires_ack}
        if self.run_id is not None:
            result['run_id'] = self.run_id
        return result


def _boundary(function):
    @wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except CliWorkerError:
            raise
        except StateError as exc:
            raise CliWorkerError(exc.reason) from None
        except _STATE_FAILURES:
            raise CliWorkerError('STATE_UNAVAILABLE') from None
    return call


def adapter_for(leader, provider):
    if provider not in PROVIDERS:
        raise CliWorkerError('UNKNOWN_PROVIDER')
    if _LEADER_PROVIDER.get(leader, leader) == provider:
        raise CliWorkerError('SELF_PAIR_UNSUPPORTED')
    if (leader, provider) not in SUPPORTED_PAIRS:
        raise CliWorkerError('PAIR_UNSUPPORTED')
    if provider == 'codex':
        import ct_codex_cli
        return ct_codex_cli
    import ct_agy_cli
    return ct_agy_cli


def _model_policy(source_root):
    try:
        return ct_worker_models.load_policy(source_root)
    except ValueError:
        raise CliWorkerError('MODEL_POLICY_UNAVAILABLE') from None


def providers_for(leader):
    return tuple(provider for provider in PROVIDERS if (leader, provider) in SUPPORTED_PAIRS)


def normalize_command(text):
    if not isinstance(text, str) or '\n' in text or '\r' in text:
        return text
    command = text.lstrip()
    match = _MSYS_COMMAND_PATH.match(command)
    if match:
        return '/coding-team' + command[match.end():]
    return text


def parse_command(text):
    if not isinstance(text, str) or '\n' in text.strip() or '\r' in text.strip():
        return None
    words = text.strip().lower().split()
    if len(words) == 3 and words[0] in COMMAND_PREFIXES and (words[1] in PROVIDERS or words[1] == 'all') and words[2] in ('on', 'off'):
        return words[1], words[2]
    return None


def help_lines(leader=None):
    leaders = [leader] if leader is not None else sorted({pair[0] for pair in SUPPORTED_PAIRS})
    lines = []
    if leader is not None:
        supported = providers_for(leader)
        if supported:
            lines.append(f'/coding-team all on|off - allow or disable every CLI worker this Leader supports '
                         f'({", ".join(supported)}) in this chat/workspace')
    for provider in PROVIDERS:
        pairs = [name for name in leaders if (name, provider) in SUPPORTED_PAIRS]
        if not pairs:
            continue
        lines += [f'/coding-team {provider} on|off - allow or disable {provider.capitalize()} CLI '
                  'in this chat/workspace (default OFF)',
                  'Supported external pair on Windows: '
                  + ', '.join(f'{_LEADER_NAMES[name]} Leader -> {provider.capitalize()} CLI' for name in pairs) + '.',
                  f'Leader: external inspect {provider}, choose a current model, external run {provider}, '
                  f'verify workspace diff, external ack {provider}.']
    return lines


def current_workspace():
    cwd = Path.cwd().absolute()
    ct_storage.reject_links(cwd, Path(cwd.anchor))
    if not cwd.is_dir():
        raise CliWorkerError('INVALID_WORKSPACE')
    root = next((parent for parent in (cwd, *cwd.parents) if os.path.lexists(parent / '.git')), None)
    if root is None:
        return cwd.resolve()
    ct_storage.reject_links(root / '.git', Path(root.anchor))
    probe = _git_output(root, '--show-toplevel')
    if probe is None or not Path(probe).is_absolute() or Path(probe).resolve() != root.resolve():
        raise CliWorkerError('INVALID_WORKSPACE')
    return root.resolve()


def _git_output(workspace, *arguments):
    # Absolute invocation avoids Windows searching for a binary in the project.
    binary = 'git.exe' if os.name == 'nt' else 'git'
    for raw in os.get_exec_path():
        directory = Path(raw.strip('"'))
        if not directory.is_absolute():
            continue
        candidate = directory / binary
        try:
            executable = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if (candidate.is_relative_to(workspace) or executable.is_relative_to(workspace)
                or not executable.is_file() or not os.access(executable, os.X_OK)):
            continue
        local_env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
        try:
            probe = subprocess.run([str(executable), '-C', str(workspace), 'rev-parse', *arguments],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, env=local_env, timeout=5, check=False)
            return probe.stdout.decode('utf-8').rstrip('\r\n') if probe.returncode == 0 else None
        except (OSError, UnicodeError, subprocess.TimeoutExpired):
            return None
    return None


def _workspace_key(path):
    path = Path(path)
    if not path.is_absolute() or not path.is_dir():
        raise CliWorkerError('INVALID_WORKSPACE')
    ct_storage.reject_links(path, Path(path.anchor))
    return os.path.normcase(str(path.resolve())).replace('\\', '/')


def _context(cfg, env, home, provider):
    adapter = adapter_for(cfg['platform'], provider)
    trusted = chat_id_from_env(cfg, env)
    if trusted is None or len(trusted) > 256 or any(ord(char) < 32 for char in trusted):
        raise CliWorkerError('TRUSTED_CHAT_REQUIRED')
    # Preserve the installed lock name and SQLite location used by older workers.
    lock_base = target_paths(cfg, 'user', env, home, None)['state_file'].absolute()
    ct_storage.reject_links(lock_base.with_name(lock_base.name + '.lock'), Path(lock_base.anchor))
    workspace = current_workspace()
    owner = (cfg['platform'], trusted, _workspace_key(workspace), provider)
    return adapter, lock_base, workspace, owner, Store(lock_base)


@_boundary
def control(cfg, env, home, provider, action):
    if action not in ('on', 'off'):
        raise CliWorkerError('INVALID_ACTION')
    _, lock_base, workspace, owner, store = _context(cfg, env, home, provider)
    with ct_storage.locked(lock_base):
        with store.transaction() as connection:
            result = store.set_activation(connection, owner, action == 'on')
    return dict(result, provider=provider, workspace=str(workspace), platform=owner[0], chat_id=owner[1])


@_boundary
def control_all(cfg, env, home, action):
    if action not in ('on', 'off'):
        raise CliWorkerError('INVALID_ACTION')
    platform = cfg['platform']
    providers = providers_for(platform)
    if not providers:
        return {
            'status': 'ERROR',
            'reason': 'NO_CLI_WORKERS',
            'provider': 'all',
            'action': action,
            'platform': platform,
            'hint': f'{_LEADER_NAMES.get(platform, platform)} Leader has no supported CLI workers.',
        }
    results = {}
    ok = True
    for provider in providers:
        try:
            results[provider] = control(cfg, env, home, provider, action)
        except CliWorkerError as error:
            results[provider] = error.as_dict()
            ok = False
    return {
        'provider': 'all',
        'action': action,
        'platform': platform,
        'providers': list(providers),
        'results': results,
        'ok': ok,
    }


@_boundary
def status(cfg, env, home):
    report = {}
    for provider in providers_for(cfg['platform']):
        adapter, _, workspace, owner, store = _context(cfg, env, home, provider)
        with store.transaction(create=False) as connection:
            result = dict(store.activation(connection, owner), active_runs=store.active_count(connection, owner),
                          workspace_busy=store.workspace_busy(connection, owner[2]),
                          supported=True, workspace=str(workspace))
        try:
            adapter.find_executable(workspace, env, home)
            result['executable_found'] = True
        except Exception:
            result['executable_found'] = False
        report[provider] = result
    return report


def _identifier(value):
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _paths(value):
    if not isinstance(value, list) or len(value) > 512:
        raise CliWorkerError('INVALID_ASSIGNMENT')
    result = []
    for path in value:
        if (not isinstance(path, str) or not path or len(path) > 1024
                or any(ord(char) < 32 or char in '\\:<>"|?*' for char in path)):
            raise CliWorkerError('INVALID_ASSIGNMENT')
        parts = path.split('/')
        if any(part.casefold() in ('', '.', '..', '.git') for part in parts):
            raise CliWorkerError('INVALID_ASSIGNMENT')
        if os.name == 'nt' and any(part.endswith((' ', '.'))
                                  or _DEVICE_NAME.fullmatch(part.partition('.')[0].rstrip()) for part in parts):
            raise CliWorkerError('INVALID_ASSIGNMENT')
        if path in result:
            raise CliWorkerError('INVALID_ASSIGNMENT')
        result.append(path)
    return result


def _assignment(raw, source_root):
    if not isinstance(raw, dict) or not _REQUIRED <= raw.keys() or raw.keys() - _RUN_KEYS:
        raise CliWorkerError('INVALID_PAYLOAD')
    payload = dict(raw)
    for field in ('run_id', 'work_item_id', 'variant'):
        if not _identifier(payload[field]):
            raise CliWorkerError('INVALID_PAYLOAD')
    if 'resume_run_id' in payload and not _identifier(payload['resume_run_id']):
        raise CliWorkerError('INVALID_PAYLOAD')
    if not isinstance(payload['prompt'], str) or not payload['prompt'].strip() or len(payload['prompt']) > 262144 or '\x00' in payload['prompt']:
        raise CliWorkerError('INVALID_PAYLOAD')
    if not isinstance(payload['model'], str) or not _MODEL.fullmatch(payload['model']):
        raise CliWorkerError('INVALID_PAYLOAD')
    if 'effort' in payload and (not isinstance(payload['effort'], str) or not _IDENTIFIER.fullmatch(payload['effort'])):
        raise CliWorkerError('INVALID_PAYLOAD')
    if 'network' in payload and type(payload['network']) is not bool:
        raise CliWorkerError('INVALID_PAYLOAD')
    timeout = payload.get('timeout_seconds', 600)
    if type(timeout) not in (int, float) or not 1 <= timeout <= 3600:
        raise CliWorkerError('INVALID_PAYLOAD')
    payload['timeout_seconds'] = timeout
    try:
        roles = ct_roles.load_roles(Path(source_root) / 'agents' / 'roles')
    except (ValueError, OSError):
        raise CliWorkerError('ROLE_CATALOG_UNAVAILABLE') from None
    role = next((data for data in roles.values() if payload['variant'] in data['variants']), None)
    if role is None:
        raise CliWorkerError('INVALID_ASSIGNMENT')
    caps = role['variants'][payload['variant']]
    for name in ('read_paths', 'write_paths', 'test_paths', 'check_outputs'):
        payload[name] = _paths(payload.get(name, []))
    all_paths = set(payload['read_paths'] + payload['write_paths'] + payload['test_paths'] + payload['check_outputs'])
    if len(all_paths) != len({os.path.normcase(path) for path in all_paths}):
        raise CliWorkerError('INVALID_ASSIGNMENT')
    writes, tests, outputs = payload['write_paths'], payload['test_paths'], payload['check_outputs']
    if 'write:assigned' in caps:
        valid = bool(writes) and not outputs
    elif 'write:tests' in caps:
        valid = bool(writes) and bool(tests) and set(writes) <= set(tests) and not outputs
    else:
        valid = not writes and not tests and (not outputs or payload['variant'] == 'ct-reviewer-verify')
    if not valid:
        raise CliWorkerError('INVALID_ASSIGNMENT')
    return payload, role, caps


def _fingerprints(workspace, payload):
    inputs = {}
    may_create = set(payload['write_paths'] + payload['check_outputs'])
    for name in sorted(set(sum((payload[key] for key in ('read_paths', 'write_paths', 'test_paths', 'check_outputs')), []))):
        path = workspace / name
        try:
            ct_storage.reject_links(path, workspace)
            if not path.exists():
                if name not in may_create:
                    raise CliWorkerError('INVALID_ASSIGNMENT')
                inputs[name] = 'ABSENT'
                continue
            if not path.is_file():
                raise CliWorkerError('INVALID_ASSIGNMENT')
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                if name in may_create and os.fstat(stream.fileno()).st_nlink != 1:
                    raise CliWorkerError('INVALID_ASSIGNMENT')
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            inputs[name] = digest.hexdigest()
        except (OSError, ct_storage.LinkedPathError):
            raise CliWorkerError('INVALID_ASSIGNMENT') from None
    head = _git_output(workspace, '--verify', 'HEAD') if (workspace / '.git').exists() else None
    if head is not None and not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', head):
        raise CliWorkerError('INVALID_WORKSPACE')
    return {'head': head, 'inputs': inputs}


def _resume(store, connection, owner, payload):
    if 'resume_run_id' not in payload:
        return None
    previous = store.run(connection, payload['resume_run_id'])
    if previous is None or tuple(previous[k] for k in ('platform', 'chat', 'workspace', 'provider')) != owner or previous['work_item_id'] != payload['work_item_id'] or previous['variant'] != payload['variant']:
        raise CliWorkerError('RESUME_OWNER_MISMATCH')
    if previous['state'] != 'ACKNOWLEDGED':
        raise CliWorkerError('RESUME_NOT_ACKNOWLEDGED')
    if not previous['conversation_id']:
        raise CliWorkerError('RESUME_SESSION_UNVERIFIED')
    return previous['conversation_id']


def _adapter_failure(exc, default):
    # Exceptions with arbitrary text are never transport output. Only bounded codes survive.
    reason = getattr(exc, 'reason', None)
    return reason if isinstance(reason, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', reason) else default


def _prompt(payload, role, caps):
    contract = {key: payload[key] for key in ('variant', 'work_item_id', 'read_paths', 'write_paths', 'test_paths', 'check_outputs')}
    return (ct_roles.WORKER_CLAUSE + '\n\n' + role['body'] + '\nAssignment: '
            + json.dumps(contract, ensure_ascii=False) + '\nCapabilities: ' + ', '.join(caps)
            + '\nScope restrictions are ADVISORY; preserve other workers\' changes. '
            'Do not start nested agents or CLI sessions.\n\nTask:\n' + payload['prompt'])


def _checked_result(raw, payload, conversation):
    if not isinstance(raw, dict) or raw.get('status') not in ('SUCCESS', 'ERROR'):
        raise ValueError('invalid adapter result')
    result = {'status': raw['status'], 'reason': raw.get('reason')}
    if result['reason'] is not None and (not isinstance(result['reason'], str) or not re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', result['reason'])):
        raise ValueError('invalid adapter reason')
    session = raw.get('conversation_id')
    if session is not None and (not isinstance(session, str) or not _IDENTIFIER.fullmatch(session)):
        raise ValueError('invalid observed session')
    if conversation is not None and session is not None and session != conversation:
        raise ValueError('resume association mismatch')
    effective = raw.get('effective_model')
    if effective is not None and (not isinstance(effective, str) or not _MODEL.fullmatch(effective)):
        raise ValueError('invalid effective model')
    response = raw.get('response')
    if response is not None and (not isinstance(response, str) or len(response) > 4 * 1024 * 1024):
        raise ValueError('invalid response')
    if result['status'] == 'SUCCESS' and (not response or not session):
        raise ValueError('missing success association')
    result.update(requested_model=payload['model'], effective_model=effective,
                  conversation_id=session, response=response)
    issues = raw.get('tool_issues')
    if issues is not None:
        if (not isinstance(issues, dict) or set(issues) != {'denied', 'failed'}
                or any(type(value) is not int or value < 0 for value in issues.values())):
            raise ValueError('invalid tool issues')
        result['tool_issues'] = dict(issues)
    return result


def _run(env, home, adapter, lock_base, workspace, owner, store, raw, source_root):
    payload, role, caps = _assignment(raw, source_root)
    with ct_storage.locked(lock_base):
        with store.transaction(create=False) as connection:
            initial = store.activation(connection, owner)
            if not initial['enabled']:
                raise CliWorkerError('WORKER_OFF')
            conversation = _resume(store, connection, owner, payload)
    try:
        executable = adapter.find_executable(workspace, env, home)
        catalog = adapter.inspect(executable, workspace, env)
        models = ct_worker_models.annotate(owner[3], catalog['models'], _model_policy(source_root))
        selected = [item for item in models if item['id'] == payload['model']]
        if len(selected) != 1:
            raise CliWorkerError('MODEL_UNAVAILABLE')
        if not selected[0]['eligible']:
            raise CliWorkerError('MODEL_NOT_ELIGIBLE')
        if 'effort' in payload and payload['effort'] not in (selected[0].get('efforts') or ()):
            raise CliWorkerError('EFFORT_UNAVAILABLE')
        remaining = selected[0].get('remaining_fraction')
        if remaining is not None and (type(remaining) not in (int, float) or not math.isfinite(remaining) or not 0 <= remaining <= 1):
            raise CliWorkerError('INVALID_MODEL_CATALOG')
        if remaining == 0:
            raise CliWorkerError('MODEL_QUOTA_EXHAUSTED')
        baseline = _fingerprints(workspace, payload)
        can_write = bool(payload['write_paths'] or payload['check_outputs'])
        extra = {key: payload[key] for key in ('effort', 'network') if key in payload}
        invocation = adapter.prepare(executable, workspace, env, home, prompt=_prompt(payload, role, caps),
                                     model=payload['model'], conversation_id=conversation,
                                     timeout=payload['timeout_seconds'], can_write=can_write,
                                     can_shell=any(cap in caps for cap in ('shell', 'shell:checks', 'browser_testing')),
                                     **extra)
        guarantees = (adapter.guarantees(can_write=can_write) if hasattr(adapter, 'guarantees')
                      else {'write_scope': 'ADVISORY'})
        job_identity = new_job_identity()
    except CliWorkerError:
        raise
    except Exception as exc:
        raise CliWorkerError(_adapter_failure(exc, 'ADAPTER_PREFLIGHT_FAILED')) from None
    run_id = payload['run_id']
    reservation_written = False
    handle = None
    try:
        with ct_storage.locked(store.run_lock(run_id)):
            try:
                with ct_storage.locked(lock_base):
                    with store.transaction() as connection:
                        current = store.activation(connection, owner)
                        if not current['enabled'] or current['epoch'] != initial['epoch']:
                            raise CliWorkerError('ACTIVATION_CHANGED')
                        if _resume(store, connection, owner, payload) != conversation:
                            raise CliWorkerError('RESUME_SESSION_UNVERIFIED')
                        if _fingerprints(workspace, payload) != baseline:
                            raise CliWorkerError('BASELINE_CHANGED')
                        store.reserve(connection, owner, payload, {'baseline': baseline,
                                      'scope': {key: payload[key] for key in _SCOPE_FIELDS},
                                      'exclusive': True, 'job_identity': job_identity})
                        # Commit or connection close can fail after the row is durable.
                        reservation_written = True
                    # Reservation commits before child creation. Agy OFF uses the same lock.
                    try:
                        handle = process_start(invocation, job_identity=job_identity)
                    except BaseException as exc:
                        started = getattr(exc, 'started', True) is not False
                        stopped = getattr(exc, 'stopped', False) is True
                        reason = _adapter_failure(exc, 'PROCESS_START_FAILED')
                        with store.transaction() as connection:
                            store.finish(connection, run_id, stopped=stopped, reason=reason, not_started=not started)
                        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                            raise
                        return {'run_id': run_id, 'status': 'ERROR' if stopped or not started else 'UNKNOWN',
                                'reason': reason, 'requires_ack': started, 'requested_model': payload['model'],
                                'baseline': baseline}
            except BaseException:
                if handle is not None:
                    try:
                        handle.cancel()
                        handle.wait(.1)
                    except Exception:
                        # No stopped proof was persisted. Ack can still query this Job.
                        pass
                raise
            return _wait_for_result(handle, adapter, store, workspace, payload, baseline, conversation,
                                    guarantees)
    except _STATE_FAILURES:
        if not reservation_written:
            raise
        return {'run_id': run_id, 'status': 'UNKNOWN', 'reason': 'STATE_UNAVAILABLE',
                'requested_model': payload['model'], 'requires_ack': True, 'baseline': baseline}


def _wait_for_result(handle, adapter, store, workspace, payload, baseline, conversation, guarantees):
    run_id = payload['run_id']
    try:
        capture = handle.wait(payload['timeout_seconds'])
    except BaseException as exc:
        with store.transaction() as connection:
            store.finish(connection, run_id, stopped=False, reason='PROCESS_WAIT_FAILED')
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return {'run_id': run_id, 'status': 'UNKNOWN', 'reason': 'PROCESS_WAIT_FAILED',
                'requested_model': payload['model'], 'requires_ack': True, 'baseline': baseline}
    stopped = getattr(capture, 'stopped', False) is True
    # Persist quiescence before invoking output handlers, so a handler crash is recoverable.
    with store.transaction() as connection:
        store.finish(connection, run_id, stopped=stopped,
                     reason='OUTPUT_PENDING' if stopped else 'TREE_NOT_STOPPED')
    if not stopped:
        result = {'status': 'UNKNOWN', 'reason': 'TREE_NOT_STOPPED', 'requested_model': payload['model'],
                  'conversation_id': None, 'effective_model': None, 'response': None}
    else:
        try:
            result = _checked_result(adapter.decode(capture, workspace=workspace, model=payload['model'],
                                                   conversation_id=conversation), payload, conversation)
        except Exception as exc:
            result = {'status': 'ERROR', 'reason': _adapter_failure(exc, 'ADAPTER_DECODE_FAILED'),
                      'requested_model': payload['model'], 'conversation_id': None, 'effective_model': None}
        with store.transaction() as connection:
            store.finish(connection, run_id, stopped=stopped, reason=result['reason'],
                         conversation_id=result.get('conversation_id'))
    return dict(result, run_id=run_id, requires_ack=True, baseline=baseline,
                workspace=str(workspace), reservation='EXCLUSIVE', guarantees=dict(guarantees))


def _ack_metadata(raw):
    metadata = json.loads(raw) if isinstance(raw, str) else None
    if not isinstance(metadata, dict):
        raise StateError('STATE_UNAVAILABLE')
    scope, baseline = metadata.get('scope'), metadata.get('baseline')
    if (not isinstance(scope, dict) or scope.keys() != set(_SCOPE_FIELDS)
            or not isinstance(baseline, dict) or baseline.keys() != {'head', 'inputs'}):
        raise StateError('STATE_UNAVAILABLE')
    paths = {path for key in _SCOPE_FIELDS for path in _paths(scope[key])}
    head, inputs = baseline['head'], baseline['inputs']
    if ((head is not None and (not isinstance(head, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', head)))
            or not isinstance(inputs, dict) or inputs.keys() != paths
            or any(not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}|ABSENT', value)
                   for value in inputs.values())):
        raise StateError('STATE_UNAVAILABLE')
    return scope, baseline, metadata.get('job_identity')


def _ack(store, workspace, owner, payload):
    if not isinstance(payload, dict) or set(payload) != {'run_id', 'evidence'} or not _identifier(payload.get('run_id')):
        raise CliWorkerError('INVALID_PAYLOAD')
    evidence = payload['evidence']
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 8192 or '\x00' in evidence:
        raise CliWorkerError('INVALID_PAYLOAD')
    run_id = payload['run_id']
    lock_acquired = owned_active = False
    try:
        with ct_storage.locked(store.run_lock(run_id), timeout=0):
            lock_acquired = True
            with store.transaction(create=False) as connection:
                row = store.run(connection, run_id, parse_metadata=False) if connection is not None else None
                if row is None:
                    raise CliWorkerError('RUN_NOT_FOUND')
                if tuple(row[key] for key in ('platform', 'chat', 'workspace', 'provider')) != owner:
                    raise CliWorkerError('RUN_OWNER_MISMATCH')
                if row['state'] == 'ACKNOWLEDGED':
                    raise CliWorkerError('RUN_ALREADY_ACKNOWLEDGED')
                if row['state'] == 'NOT_STARTED':
                    raise CliWorkerError('RUN_NOT_STARTED')
                owned_active = True
            if row['stopped'] not in (0, 1) or row['state'] not in ('RUNNING', 'UNKNOWN', 'NEEDS_ACK'):
                raise StateError('STATE_UNAVAILABLE')
            scope, baseline, job_identity = _ack_metadata(row['metadata'])
            if not row['stopped'] and not job_is_stopped(job_identity):
                raise CliWorkerError('TREE_NOT_STOPPED', requires_ack=True, run_id=run_id)
            observed = _fingerprints(workspace, scope)
            with store.transaction() as connection:
                store.acknowledge(connection, run_id, evidence, observed)
            return {'status': 'ACKNOWLEDGED', 'run_id': run_id, 'requires_ack': False,
                    'baseline': baseline, 'observed': observed}
    except CliWorkerError as exc:
        if owned_active and not exc.requires_ack:
            raise CliWorkerError(exc.reason, requires_ack=True, run_id=run_id) from None
        raise
    except _STATE_FAILURES as exc:
        if owned_active:
            raise CliWorkerError('STATE_UNAVAILABLE', requires_ack=True, run_id=run_id) from None
        if isinstance(exc, TimeoutError) and not lock_acquired:
            raise CliWorkerError('RUN_ACTIVE', requires_ack=True, run_id=run_id) from None
        raise


@_boundary
def execute(cfg, env, home, provider, operation, payload, source_root):
    adapter, lock_base, workspace, owner, store = _context(cfg, env, home, provider)
    if operation == 'ack':
        return _ack(store, workspace, owner, payload)
    if operation == 'run':
        return _run(env, home, adapter, lock_base, workspace, owner, store, payload, source_root)
    if operation == 'inspect':
        if payload not in (None, {}):
            raise CliWorkerError('INVALID_PAYLOAD')
        with ct_storage.locked(lock_base):
            with store.transaction(create=False) as connection:
                if not store.activation(connection, owner)['enabled']:
                    raise CliWorkerError('WORKER_OFF')
        policy = _model_policy(source_root)
        try:
            executable = adapter.find_executable(workspace, env, home)
            catalog = dict(adapter.inspect(executable, workspace, env), provider=provider, workspace=str(workspace))
            catalog['models'] = ct_worker_models.annotate(provider, catalog['models'], policy)
            return catalog
        except Exception as exc:
            raise CliWorkerError(_adapter_failure(exc, 'ADAPTER_INSPECT_FAILED')) from None
    raise CliWorkerError('INVALID_OPERATION')
