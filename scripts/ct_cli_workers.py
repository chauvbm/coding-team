"""Provider-neutral, fail-closed headless worker controller.

All phase-one turns reserve their entire canonical workspace, including roles
whose file restrictions are advisory. Prompt/response/raw transport output never
enter the coordination database. A stopped tree and a Leader ack are separate.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from functools import wraps
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from uuid import uuid4

import ct_roles
import ct_storage
import ct_worker_models
from ct_cli_process import job_is_stopped, new_job_identity, start as process_start
from ct_platform import chat_id_from_env, resolve_config_root, target_paths
from ct_cli_worker_state import StateError, Store, new_dot_lease, run_holds_lease

PROVIDERS = ('agy', 'claude', 'codex', 'dot')
# Leader platform -> provider pairs with a verified adapter.
SUPPORTED_PAIRS = frozenset({('codex', 'agy'), ('codex', 'dot'),
                             ('claude-code', 'agy'), ('claude-code', 'codex')})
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
_WRITE_CAPS = ('write:assigned', 'write:tests')
_UNTRUSTED_RESPONSE_LIMIT = 1024 * 1024
_STATE_FAILURES = (StateError, sqlite3.Error, OSError, ct_storage.LinkedPathError, json.JSONDecodeError)


class CliWorkerError(ValueError):
    def __init__(self, reason, *, requires_ack=False, run_id=None, detail=None, hint=None):
        super().__init__(reason)
        self.reason = reason
        self.requires_ack = requires_ack
        self.run_id = run_id
        self.detail = detail
        self.hint = hint

    def as_dict(self):
        result = {'status': 'ERROR', 'reason': self.reason, 'requires_ack': self.requires_ack}
        if self.run_id is not None:
            result['run_id'] = self.run_id
        if self.detail is not None:
            result['detail'] = self.detail
        if self.hint is not None:
            result['hint'] = self.hint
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
    if provider not in providers_for(leader):
        raise CliWorkerError('PAIR_UNSUPPORTED')
    if provider == 'dot':
        import ct_dot_worker
        return ct_dot_worker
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
    return tuple(provider for provider in PROVIDERS if (leader, provider) in SUPPORTED_PAIRS
                 and (provider != 'dot' or sys.platform == 'win32'))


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
    if (words and words[0] in COMMAND_PREFIXES
            and words[1:] in (['dot', 'select', 'agent'], ['dot', 'agent'])):
        return 'dot', 'agent'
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
        pairs = [name for name in leaders if provider in providers_for(name)]
        if not pairs:
            continue
        if provider == 'dot':
            lines += ['/coding-team dot on|off - allow or disable Dot via the Codex CLI on Windows (default OFF)',
                      '/coding-team dot select agent - choose a model and reasoning effort for enabled Dot',
                      'Dot: external inspect dot, external run dot, external reconcile dot if delivery is '
                      'uncertain, verify the workspace diff, external ack dot. '
                      'Use uv run --script for Dot run and reconcile.']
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


def _admission_lock_base(home):
    base = (Path(home) / '.coding-team' / 'workspace-admission').absolute()
    ct_storage.reject_links(ct_storage.lock_path(base), Path(base.anchor))
    return base


def _workspaces_overlap(left, right):
    return (left == right
            or right.startswith(left.rstrip('/\\') + '/')
            or left.startswith(right.rstrip('/\\') + '/'))


class _LeaseRegistry:
    def __init__(self, home):
        self.path = (Path(home) / '.coding-team' / 'workspace-leases.sqlite3').absolute()

    @contextmanager
    def transaction(self, *, create=True):
        ct_storage.reject_links(self.path, Path(self.path.anchor))
        if not create and not self.path.exists():
            yield None
            return
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            ct_storage.reject_links(self.path, Path(self.path.anchor))
        connection = sqlite3.connect(self.path if create else self.path.as_uri() + '?mode=ro',
                                     uri=not create, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            if create:
                connection.execute('PRAGMA synchronous=FULL')
                connection.execute('BEGIN IMMEDIATE')
                version = connection.execute('PRAGMA user_version').fetchone()[0]
                if version not in (0, 1):
                    raise StateError('STATE_SCHEMA_UNSUPPORTED')
                connection.execute('''CREATE TABLE IF NOT EXISTS leases (
                    run_id TEXT NOT NULL, platform TEXT NOT NULL,
                    workspace TEXT NOT NULL, store_path TEXT NOT NULL,
                    PRIMARY KEY(platform, run_id))''')
                connection.execute('PRAGMA user_version=1')
            else:
                if connection.execute('PRAGMA user_version').fetchone()[0] != 1:
                    raise StateError('STATE_SCHEMA_UNSUPPORTED')
                connection.execute('BEGIN')
            yield connection
            connection.commit()
        except BaseException:
            if connection.in_transaction:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise
        finally:
            connection.close()

    def delete(self, platform, run_id, store_path):
        """Remove only this store's row: another profile may reuse the run ID."""
        try:
            ct_storage.reject_links(self.path, Path(self.path.anchor))
            if not self.path.exists():
                return
            connection = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=5,
                                         isolation_level=None)
            try:
                connection.execute('PRAGMA synchronous=FULL')
                connection.execute('BEGIN IMMEDIATE')
                if connection.execute('PRAGMA user_version').fetchone()[0] != 1:
                    connection.rollback()
                    return
                connection.execute('DELETE FROM leases WHERE platform=? AND run_id=? AND store_path=?',
                                   (platform, run_id, os.path.abspath(store_path)))
                connection.commit()
            except BaseException:
                if connection.in_transaction:
                    try:
                        connection.rollback()
                    except sqlite3.Error:
                        pass
                raise
            finally:
                connection.close()
        except _STATE_FAILURES:
            pass

    def contains(self, platform, run_id, workspace, store_path):
        with self.transaction(create=False) as connection:
            return connection is not None and connection.execute(
                'SELECT 1 FROM leases WHERE platform=? AND run_id=? AND workspace=? AND store_path=?',
                (platform, run_id, workspace, os.path.abspath(store_path))).fetchone() is not None


def _inspect_lease(store_path, run_id):
    """Return 'STALE', 'ACTIVE', or 'UNVERIFIABLE' for a recorded lease row."""
    if not isinstance(store_path, str) or not store_path or not isinstance(run_id, str) or not run_id:
        return 'UNVERIFIABLE'
    path = Path(store_path)
    if not path.is_absolute():
        return 'UNVERIFIABLE'
    path = Path(os.path.abspath(path))
    try:
        ct_storage.reject_links(path, Path(path.anchor))
        if not path.exists():
            return 'STALE'
        connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5,
                                     isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            if connection.execute('PRAGMA user_version').fetchone()[0] != 1:
                return 'UNVERIFIABLE'
            connection.execute('BEGIN')
            row = connection.execute('SELECT state, provider, metadata FROM runs WHERE run_id=?',
                                     (run_id,)).fetchone()
            connection.commit()
        except BaseException:
            if connection.in_transaction:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise
        finally:
            connection.close()
        return 'ACTIVE' if row is not None and run_holds_lease(row) else 'STALE'
    except (*_STATE_FAILURES, ValueError):
        return 'UNVERIFIABLE'


def _this_store_holders(connection, owner):
    workspace = owner[2]
    rows = connection.execute(
        "SELECT run_id, platform, chat, workspace, provider, state, metadata FROM runs "
        "WHERE state NOT IN ('ACKNOWLEDGED','NOT_STARTED')"
    )
    holders = []
    for row in rows:
        other = row['workspace']
        if _workspaces_overlap(workspace, other) and run_holds_lease(row):
            holders.append({
                'source': 'this_store',
                'provider': row['provider'],
                'run_id': row['run_id'],
                'state': row['state'],
                'same_chat': row['platform'] == owner[0] and row['chat'] == owner[1],
            })
    return holders


def _busy_hint(holders):
    for holder in holders:
        if holder.get('source') == 'this_store' and holder.get('same_chat'):
            if holder['provider'] == 'dot' and holder['state'] in ('RUNNING', 'UNKNOWN'):
                return f'Check external reconcile dot for {holder["run_id"]} before acknowledging it.'
            ack_payload = json.dumps({'run_id': holder['run_id'], 'evidence': '...'})
            return f'Verify the workspace, then run: external ack {holder["provider"]} with {ack_payload}'
    return 'Another chat or app owns this workspace; its Leader must acknowledge the run.'


def _check_and_prune_leases(connection, workspace_key, *, own_store_path=None, prune=True):
    own_key = os.path.normcase(os.path.abspath(own_store_path)) if own_store_path is not None else None
    holders = []
    rows = [dict(row) for row in connection.execute(
        'SELECT run_id, platform, workspace, store_path FROM leases')]
    for row in rows:
        workspace = row['workspace']
        if not isinstance(workspace, str) or not workspace:
            holders.append({
                'source': 'other_store',
                'platform': row.get('platform'),
                'run_id': row.get('run_id'),
                'state': 'UNVERIFIABLE',
            })
            continue
        if not _workspaces_overlap(workspace_key, workspace):
            continue
        store_path = row['store_path']
        is_own = (own_key is not None and isinstance(store_path, str) and store_path
                  and Path(store_path).is_absolute()
                  and os.path.normcase(os.path.abspath(store_path)) == own_key)
        verdict = _inspect_lease(store_path, row['run_id'])
        if verdict == 'STALE':
            if prune:
                connection.execute('DELETE FROM leases WHERE platform=? AND run_id=?',
                                   (row['platform'], row['run_id']))
        elif is_own:
            continue
        elif verdict == 'UNVERIFIABLE':
            holders.append({
                'source': 'other_store',
                'platform': row['platform'],
                'run_id': row['run_id'],
                'state': 'UNVERIFIABLE',
            })
        else:
            holders.append({
                'source': 'other_store',
                'platform': row['platform'],
                'run_id': row['run_id'],
            })
    return holders


def _reserve_workspace(connection, home, store, owner, payload, metadata):
    """Record a run's workspace lease while holding both admission locks."""
    run_id = payload['run_id']
    if store.run(connection, run_id, parse_metadata=False) is not None:
        raise CliWorkerError('RUN_ID_USED')
    own_holders = _this_store_holders(connection, owner)
    if own_holders:
        lease_holders = []
        registry = _LeaseRegistry(home)
        try:
            with registry.transaction(create=False) as leases:
                if leases is not None:
                    lease_holders = _check_and_prune_leases(
                        leases, owner[2], own_store_path=store.path, prune=False)
        except _STATE_FAILURES:
            pass
        holders = own_holders + lease_holders
        raise CliWorkerError('WORKSPACE_BUSY', detail={'holders': holders},
                             hint=_busy_hint(holders))
    lease_error = None
    busy_holders = []
    registry = _LeaseRegistry(home)
    with registry.transaction(create=True) as leases:
        busy_holders = _check_and_prune_leases(
            leases, owner[2], own_store_path=store.path, prune=True)
        if busy_holders:
            lease_error = 'WORKSPACE_BUSY'
        else:
            existing = leases.execute(
                'SELECT store_path FROM leases WHERE platform=? AND run_id=?',
                (owner[0], run_id)).fetchone()
            if existing is not None:
                if _inspect_lease(existing['store_path'], run_id) == 'STALE':
                    leases.execute('DELETE FROM leases WHERE platform=? AND run_id=?',
                                   (owner[0], run_id))
                else:
                    lease_error = 'RUN_ID_USED'
        if lease_error is None:
            if owner[3] == 'dot':
                metadata.update(new_dot_lease())
            store.reserve(connection, owner, payload, metadata)
            leases.execute(
                'INSERT INTO leases (run_id, platform, workspace, store_path) VALUES (?,?,?,?)',
                (run_id, owner[0], owner[2], os.path.abspath(store.path)))
    if lease_error is not None:
        if lease_error == 'WORKSPACE_BUSY':
            raise CliWorkerError('WORKSPACE_BUSY', detail={'holders': busy_holders},
                                 hint=_busy_hint(busy_holders))
        raise CliWorkerError(lease_error)


def _registry_busy(home, workspace_key, *, own_store_path):
    own_key = os.path.normcase(os.path.abspath(own_store_path))
    registry = _LeaseRegistry(home)
    try:
        with registry.transaction(create=False) as connection:
            if connection is None:
                return False
            rows = [dict(row) for row in connection.execute(
                'SELECT run_id, platform, workspace, store_path FROM leases')]
    except _STATE_FAILURES:
        return True
    for row in rows:
        workspace = row['workspace']
        if not isinstance(workspace, str) or not workspace:
            return True
        if not _workspaces_overlap(workspace_key, workspace):
            continue
        store_path = row['store_path']
        if isinstance(store_path, str) and store_path and Path(store_path).is_absolute():
            if os.path.normcase(os.path.abspath(store_path)) == own_key:
                continue
        if _inspect_lease(store_path, row['run_id']) != 'STALE':
            return True
    return False


def _dot_environment(cfg, env, home, workspace):
    root = resolve_config_root(cfg, env, Path(home))
    if not root.is_absolute():
        raise CliWorkerError('DOT_ABSOLUTE_CODEX_HOME_REQUIRED')
    ct_storage.reject_links(root, Path(root.anchor))
    root = root.resolve()
    if root.is_relative_to(workspace):
        raise CliWorkerError('DOT_CODEX_HOME_INSIDE_WORKSPACE')
    return dict(env, CODEX_HOME=str(root))


def _context(cfg, env, home, provider, *, check_dot_profile=True):
    adapter = adapter_for(cfg['platform'], provider)
    trusted = chat_id_from_env(cfg, env)
    if trusted is None or len(trusted) > 256 or any(ord(char) < 32 for char in trusted):
        raise CliWorkerError('TRUSTED_CHAT_REQUIRED')
    workspace = current_workspace()
    if provider == 'dot' and check_dot_profile:
        env = _dot_environment(cfg, env, home, workspace)
    # Preserve the installed lock name and SQLite location used by older workers.
    lock_base = target_paths(cfg, 'user', env, home, None)['state_file'].absolute()
    ct_storage.reject_links(ct_storage.lock_path(lock_base), Path(lock_base.anchor))
    owner = (cfg['platform'], trusted, _workspace_key(workspace), provider)
    return adapter, lock_base, workspace, owner, Store(lock_base)


def _check_dot_room(store, connection, owner, *, other_chat_only=False, handoff_run=None):
    holder = store.dot_room_holder(connection, owner)
    if holder and (not other_chat_only or not holder['same_chat']):
        if holder['run_id'] == handoff_run and holder['can_handoff']:
            store.release_dot_for_handoff(connection, handoff_run)
            return
        raise CliWorkerError('DOT_ROOM_BUSY', run_id=holder['run_id'], detail=holder,
                             hint='Wait for this Dot reservation to end or expire before retrying.')


def _dot_agent(adapter, lock_base, workspace, owner, store, env, home, dot_selection, handoff_run):
    from ct_dot_batch import valid_worker_settings
    from ct_dot_models import list_models

    if dot_selection is not None:
        token, model_number, effort_number = dot_selection
        if (not re.fullmatch(r'[a-f0-9]{32}', token)
                or any(not re.fullmatch(r'[1-9][0-9]{0,3}', choice) for choice in (model_number, effort_number))):
            raise CliWorkerError('INVALID_DOT_SELECTION')
        with ct_storage.locked(lock_base), store.transaction() as connection:
            activation = store.activation(connection, owner)
            if not activation['enabled']:
                raise CliWorkerError('WORKER_OFF')
            _check_dot_room(store, connection, owner, other_chat_only=True, handoff_run=handoff_run)
            models = store.dot_catalog(connection, owner, token)
            try:
                model = models[int(model_number) - 1]
                effort = model['reasoning_efforts'][int(effort_number) - 1]
            except IndexError:
                raise CliWorkerError('INVALID_DOT_SELECTION') from None
            settings = {'model': model['model'], 'reasoning_effort': effort}
            if not valid_worker_settings(**settings):
                raise CliWorkerError('INVALID_DOT_SELECTION')
            store.set_dot_settings(connection, owner, settings)
            store.clear_dot_selection(connection, owner, token)
            return dict(store.activation(connection, owner), model_settings=settings, ready=True)

    token = uuid4().hex
    with ct_storage.locked(lock_base), store.transaction() as connection:
        if not store.activation(connection, owner)['enabled']:
            raise CliWorkerError('WORKER_OFF')
        _check_dot_room(store, connection, owner, other_chat_only=True, handoff_run=handoff_run)
        store.begin_dot_selection(connection, owner, token)
    try:
        executable = adapter.find_executable(workspace, env, home)
        models = list_models(executable, workspace=workspace, env=env)
        with ct_storage.locked(lock_base), store.transaction() as connection:
            store.set_dot_catalog(connection, owner, token, models)
            activation = store.activation(connection, owner)
            settings = store.dot_settings(connection, owner)
    except CliWorkerError:
        with ct_storage.locked(lock_base), store.transaction() as connection:
            store.clear_dot_selection(connection, owner, token)
        raise
    return dict(activation, status='DOT_SELECTION_REQUIRED', selection_id=token, models=models,
                model_settings=settings, ready=settings is not None, availability_verified=False)


def _set_activations(cfg, env, home, providers, *, enabled, handoff_run=None):
    # Disabling workers must remain possible if the Dot runtime cannot use this profile.
    _, lock_base, workspace, owner, store = _context(cfg, env, home, providers[-1], check_dot_profile=enabled)
    with ct_storage.locked(lock_base), store.transaction() as connection:
        if enabled and 'dot' in providers:
            _check_dot_room(store, connection, (*owner[:3], 'dot'), other_chat_only=True, handoff_run=handoff_run)
        activations = {}
        for provider in providers:
            worker_owner = (*owner[:3], provider)
            state = store.set_activation(connection, worker_owner, enabled)
            if provider == 'dot':
                if not enabled:
                    store.clear_dot_selection(connection, worker_owner)
                settings = store.dot_settings(connection, worker_owner)
                state.update(model_settings=settings, ready=enabled and settings is not None)
            activations[provider] = state
    return {'workspace': str(workspace), 'platform': owner[0], 'chat_id': owner[1]}, activations


@_boundary
def _control_all(cfg, env, home, action, providers, handoff_run):
    if handoff_run is not None and (action != 'on' or 'dot' not in providers or not _identifier(handoff_run)):
        raise CliWorkerError('INVALID_DOT_HANDOFF')
    if not providers:
        platform = cfg['platform']
        return {
            'status': 'ERROR',
            'reason': 'NO_CLI_WORKERS',
            'provider': 'all',
            'action': action,
            'platform': platform,
            'hint': f'{_LEADER_NAMES.get(platform, platform)} Leader has no supported CLI workers.',
        }
    context, activations = _set_activations(cfg, env, home, providers, enabled=action == 'on', handoff_run=handoff_run)
    results = {name: dict(context, provider=name, **state) for name, state in activations.items()}
    return dict(context, provider='all', action=action, providers=list(providers),
                results=results, external_workers=activations, ok=True)


@_boundary
def control(cfg, env, home, provider, action, *, dot_selection=None, handoff_run=None):
    if handoff_run is not None and ((provider, action) not in (('dot', 'on'), ('dot', 'agent'), ('all', 'on'))
                                   or not _identifier(handoff_run)):
        raise CliWorkerError('INVALID_DOT_HANDOFF')
    if provider == 'dot' and action == 'agent':
        adapter, lock_base, workspace, owner, store = _context(cfg, env, home, provider)
        result = _dot_agent(adapter, lock_base, workspace, owner, store,
                            _dot_environment(cfg, env, home, workspace), home, dot_selection, handoff_run)
        return dict(result, workspace=str(workspace), platform=owner[0], chat_id=owner[1], provider='dot')
    if dot_selection is not None:
        raise CliWorkerError('INVALID_DOT_SELECTION')
    if action not in ('on', 'off'):
        raise CliWorkerError('INVALID_ACTION')
    if provider == 'all':
        return _control_all(cfg, env, home, action, providers_for(cfg['platform']), handoff_run)
    context, activations = _set_activations(cfg, env, home, (provider,), enabled=action == 'on',
                                           handoff_run=handoff_run)
    return dict(context, provider=provider, **activations[provider])


@_boundary
def control_all(cfg, env, home, action, *, handoff_run=None):
    if action not in ('on', 'off'):
        raise CliWorkerError('INVALID_ACTION')
    platform = cfg['platform']
    providers = providers_for(platform)
    try:
        return _control_all(cfg, env, home, action, providers, handoff_run)
    except CliWorkerError as error:
        return {'provider': 'all', 'action': action, 'platform': platform,
                'providers': list(providers), 'results': dict.fromkeys(providers, error.as_dict()), 'ok': False}


@_boundary
def status(cfg, env, home):
    report = {}
    for provider in providers_for(cfg['platform']):
        adapter, _, workspace, owner, store = _context(cfg, env, home, provider, check_dot_profile=False)
        with store.transaction(create=False) as connection:
            own_busy = store.workspace_busy(connection, owner[2])
            result = dict(store.activation(connection, owner), active_runs=store.active_count(connection, owner),
                          workspace_busy=own_busy,
                          supported=True, workspace=str(workspace))
            if provider == 'dot':
                settings = store.dot_settings(connection, owner)
                holder = store.dot_room_holder(connection, owner)
                result.update(model_settings=settings, ready=result['enabled'] and settings is not None,
                              room_busy=holder is not None, room_holder=holder,
                              pending_runs=store.active_runs(connection, owner))
        if not own_busy:
            result['workspace_busy'] = _registry_busy(home, owner[2], own_store_path=store.path)
        discovery_env = env
        if provider == 'dot':
            try:
                discovery_env = _dot_environment(cfg, env, home, workspace)
            except CliWorkerError as error:
                result['preflight_error'] = {'reason': error.reason}
        try:
            adapter.find_executable(workspace, discovery_env, home)
            result['executable_found'] = True
        except Exception:
            result['executable_found'] = False
        report[provider] = result
    return report


def _identifier(value):
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _paths(value, field='paths', *, max_paths=512, allow_root=False):
    if not isinstance(value, list) or (max_paths is not None and len(value) > max_paths):
        raise CliWorkerError('INVALID_ASSIGNMENT', detail={'field': field, 'paths': [], 'problem': 'invalid_path'})
    result = []
    seen = set()
    bad = {}
    for path in value:
        if (not isinstance(path, str) or not path or len(path) > 1024
                or any(ord(char) < 32 or char in '\\:<>"|?*' for char in path)):
            problem = 'invalid_path'
        else:
            parts = [] if allow_root and path == '.' else path.split('/')
            if '..' in parts:
                problem = 'outside_workspace'
            elif any(part.casefold() == '.git' for part in parts):
                problem = 'git_dir'
            elif any(part in ('', '.') for part in parts):
                problem = 'invalid_path'
            elif os.name == 'nt' and any(part.endswith((' ', '.'))
                                          or _DEVICE_NAME.fullmatch(part.partition('.')[0].rstrip()) for part in parts):
                problem = 'invalid_path'
            elif path in seen:
                problem = 'duplicate'
            else:
                seen.add(path)
                result.append(path)
                continue
        if isinstance(path, str) and len(path) <= 1024 and not any(ord(char) < 32 for char in path):
            bad.setdefault(problem, []).append(path)
        else:
            bad.setdefault(problem, [])
    if bad:
        problem, paths = next(iter(bad.items()))
        raise CliWorkerError('INVALID_ASSIGNMENT',
                             detail={'field': field, 'paths': list(dict.fromkeys(paths)), 'problem': problem})
    return result


def _assignment(raw, source_root, *, read_limit=512, allow_review_outputs=False):
    if not isinstance(raw, dict):
        raise CliWorkerError('INVALID_PAYLOAD', detail={'constraint': 'payload must be a JSON object'})
    missing = sorted(_REQUIRED - raw.keys())
    if missing:
        raise CliWorkerError('INVALID_PAYLOAD', detail={'missing': missing})
    unknown = sorted(raw.keys() - _RUN_KEYS)
    if unknown:
        raise CliWorkerError('INVALID_PAYLOAD',
                             detail={'field': [str(k)[:64] for k in unknown[:32]], 'constraint': 'unknown field'})
    payload = dict(raw)
    id_constraint = 'identifier matching [A-Za-z0-9][A-Za-z0-9._-]{0,127}'
    for field in ('run_id', 'work_item_id', 'variant'):
        if not _identifier(payload[field]):
            raise CliWorkerError('INVALID_PAYLOAD', detail={'field': field, 'constraint': id_constraint})
    if 'resume_run_id' in payload and not _identifier(payload['resume_run_id']):
        raise CliWorkerError('INVALID_PAYLOAD', detail={'field': 'resume_run_id', 'constraint': id_constraint})
    if (not isinstance(payload['prompt'], str) or not payload['prompt'].strip()
            or len(payload['prompt']) > 262144 or '\x00' in payload['prompt']):
        raise CliWorkerError('INVALID_PAYLOAD',
                             detail={'field': 'prompt', 'constraint': 'non-empty string up to 262144 chars without NUL'})
    if not isinstance(payload['model'], str) or not _MODEL.fullmatch(payload['model']):
        raise CliWorkerError('INVALID_PAYLOAD',
                             detail={'field': 'model', 'constraint': 'model id matching [A-Za-z0-9][A-Za-z0-9._:/-]{0,199}'})
    if 'effort' in payload and (not isinstance(payload['effort'], str) or not _IDENTIFIER.fullmatch(payload['effort'])):
        raise CliWorkerError('INVALID_PAYLOAD', detail={'field': 'effort', 'constraint': id_constraint})
    if 'network' in payload and type(payload['network']) is not bool:
        raise CliWorkerError('INVALID_PAYLOAD', detail={'field': 'network', 'constraint': 'boolean'})
    timeout = payload.get('timeout_seconds', 600)
    if type(timeout) not in (int, float) or not 1 <= timeout <= 3600:
        raise CliWorkerError('INVALID_PAYLOAD',
                             detail={'field': 'timeout_seconds', 'constraint': 'number between 1 and 3600'})
    payload['timeout_seconds'] = timeout
    try:
        roles = ct_roles.load_roles(Path(source_root) / 'agents' / 'roles')
    except (ValueError, OSError):
        raise CliWorkerError('ROLE_CATALOG_UNAVAILABLE') from None
    role = next((data for data in roles.values() if payload['variant'] in data['variants']), None)
    if role is None:
        raise CliWorkerError('INVALID_ASSIGNMENT', detail={'field': 'variant', 'paths': [], 'problem': 'scope'})
    caps = role['variants'][payload['variant']]
    for name in ('read_paths', 'write_paths', 'test_paths', 'check_outputs'):
        limit = read_limit if name == 'read_paths' else 512
        payload[name] = _paths(payload.get(name, []), name, max_paths=limit)
    seen_norm = {}
    collisions = {}
    for field in _SCOPE_FIELDS:
        for path in payload[field]:
            key = os.path.normcase(path)
            existing = seen_norm.get(key)
            if existing is None:
                seen_norm[key] = path
            elif existing != path:
                collisions.setdefault(field, []).append(path)
    if collisions:
        field, paths = next(iter(collisions.items()))
        raise CliWorkerError('INVALID_ASSIGNMENT',
                             detail={'field': field, 'paths': list(dict.fromkeys(paths)), 'problem': 'duplicate'})
    writes, tests, outputs = payload['write_paths'], payload['test_paths'], payload['check_outputs']
    if 'write:assigned' in caps:
        if not writes:
            raise CliWorkerError('INVALID_ASSIGNMENT', detail={'field': 'write_paths', 'paths': [], 'problem': 'scope'})
        extra = [path for path in outputs if path not in set(writes)]
        if extra:
            raise CliWorkerError('INVALID_ASSIGNMENT',
                                 detail={'field': 'check_outputs', 'paths': extra, 'problem': 'scope'})
    elif 'write:tests' in caps:
        if not tests:
            raise CliWorkerError('INVALID_ASSIGNMENT', detail={'field': 'test_paths', 'paths': [], 'problem': 'scope'})
        if not writes:
            raise CliWorkerError('INVALID_ASSIGNMENT', detail={'field': 'write_paths', 'paths': [], 'problem': 'scope'})
        extra_writes = [path for path in writes if path not in set(tests)]
        if extra_writes:
            raise CliWorkerError('INVALID_ASSIGNMENT',
                                 detail={'field': 'write_paths', 'paths': extra_writes, 'problem': 'scope'})
        extra_outputs = [path for path in outputs if path not in set(tests)]
        if extra_outputs:
            raise CliWorkerError('INVALID_ASSIGNMENT',
                                 detail={'field': 'check_outputs', 'paths': extra_outputs, 'problem': 'scope'})
    else:
        review_outputs = allow_review_outputs and payload['variant'] == 'ct-reviewer-verify'
        for field, values in (('write_paths', writes), ('test_paths', tests),
                              ('check_outputs', [] if review_outputs else outputs)):
            if values:
                raise CliWorkerError('INVALID_ASSIGNMENT',
                                     detail={'field': field, 'paths': list(values), 'problem': 'scope'})
        if payload.get('network'):
            raise CliWorkerError('INVALID_ASSIGNMENT', detail={'field': 'network', 'paths': [], 'problem': 'scope'})
    return payload, role, caps


def _fingerprints(workspace, payload, *, observe=False):
    inputs = {}
    root = Path(workspace).resolve()
    may_create = set(payload['write_paths'] + payload['check_outputs'])
    field_of = {}
    for field in _SCOPE_FIELDS:
        for name in payload[field]:
            field_of.setdefault(name, field)
    errors = []
    for name in sorted(field_of):
        path = workspace / name
        field = field_of[name]
        try:
            try:
                ct_storage.reject_links(path, workspace)
            except ct_storage.LinkedPathError:
                if not observe:
                    errors.append(('link', field, name))
                    continue
                inputs[name] = 'LINK'  # a worker replaced it with a link; report, never follow
                continue
            resolved = path.resolve()
            try:
                relative = resolved.relative_to(root)
            except ValueError:
                errors.append(('outside_workspace', field, name))
                continue
            if any(part.casefold() == '.git' for part in relative.parts):
                errors.append(('git_dir', field, name))
                continue
            if not path.exists():
                if not observe and name not in may_create:
                    errors.append(('missing', field, name))
                    continue
                inputs[name] = 'ABSENT'
                continue
            if not path.is_file():
                if not observe:
                    errors.append(('not_file', field, name))
                    continue
                inputs[name] = 'NOT_FILE'
                continue
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                if not observe and name in may_create and os.fstat(stream.fileno()).st_nlink != 1:
                    errors.append(('link', field, name))
                    continue
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            inputs[name] = digest.hexdigest()
        except ct_storage.LinkedPathError:
            errors.append(('link', field, name))
        except (OSError, RuntimeError):
            errors.append(('invalid_path', field, name))
    if errors:
        problem, field, _ = errors[0]
        paths = [name for err_problem, err_field, name in errors if err_problem == problem and err_field == field]
        raise CliWorkerError('INVALID_ASSIGNMENT', detail={'field': field, 'paths': paths, 'problem': problem})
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


def _safe_detail_value(value, depth=0):
    if depth > 4:
        return False
    if value is None or type(value) in (bool, int):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if isinstance(value, str):
        return len(value) <= 512
    if isinstance(value, list):
        return len(value) <= 512 and all(_safe_detail_value(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return (len(value) <= 32
                and all(isinstance(key, str) and 1 <= len(key) <= 64 and _safe_detail_value(item, depth + 1)
                        for key, item in value.items()))
    return False


def _parse_reset_dt(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith(('Z', 'z')):
        text = text[:-1] + '+00:00'
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _earliest_reset(times):
    if not times:
        return None
    if all(type(value) in (int, float) and math.isfinite(value) for value in times):
        return min(times)
    if all(isinstance(value, str) for value in times):
        parsed = [_parse_reset_dt(value) for value in times]
        if all(dt is not None for dt in parsed) and len({dt.tzinfo is not None for dt in parsed}) == 1:
            return min(zip(parsed, times), key=lambda pair: pair[0])[1]
        return min(times)
    return times[0]


def _quota_detail(catalog, model_entry):
    if not isinstance(model_entry, dict):
        return None
    quota_group = model_entry.get('quota_group')
    reset_time = None
    if quota_group is not None and isinstance(catalog, dict):
        groups = catalog.get('quota_groups')
        if isinstance(groups, list):
            group = next((item for item in groups if isinstance(item, dict) and item.get('id') == quota_group), None)
            if group is not None and isinstance(group.get('buckets'), list):
                buckets = [bucket for bucket in group['buckets'] if isinstance(bucket, dict)]
                zero_times = [bucket.get('reset_time') for bucket in buckets
                              if type(bucket.get('remaining_fraction')) in (int, float)
                              and bucket.get('remaining_fraction') == 0
                              and bucket.get('reset_time') is not None]
                all_times = [bucket.get('reset_time') for bucket in buckets if bucket.get('reset_time') is not None]
                reset_time = _earliest_reset(zero_times or all_times)
    detail = {}
    if quota_group is not None:
        detail['quota_group'] = quota_group
    if reset_time is not None:
        detail['reset_time'] = reset_time
    return detail or None


def _with_quota(result, quota):
    remaining = quota['remaining_fraction']
    updated = dict(result)
    updated['quota'] = {'remaining_fraction': remaining, 'quota_group': quota['quota_group']}
    if type(remaining) in (int, float) and remaining < 0.1:
        updated['quota_warning'] = True
    return updated


def _recheck_quota_exhausted(adapter, executable, workspace, env, model_id):
    try:
        catalog = adapter.inspect(executable, workspace, env)
        models = catalog.get('models') if isinstance(catalog, dict) else None
        if not isinstance(models, list):
            return False, None
        selected = next((item for item in models if isinstance(item, dict) and item.get('id') == model_id), None)
        if selected is None:
            return False, None
        remaining = selected.get('remaining_fraction')
        if type(remaining) in (int, float) and math.isfinite(remaining) and remaining == 0:
            return True, _quota_detail(catalog, selected)
    except Exception:
        pass
    return False, None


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
    response_limit = 4 * 1024 * 1024 if result['status'] == 'SUCCESS' else _UNTRUSTED_RESPONSE_LIMIT
    if response is not None and (not isinstance(response, str) or len(response) > response_limit):
        raise ValueError('invalid response')
    if result['status'] == 'SUCCESS' and (not response or not session):
        raise ValueError('missing success association')
    result.update(requested_model=payload['model'], effective_model=effective,
                  conversation_id=session, response=response)
    if 'response_untrusted' in raw:
        untrusted = raw['response_untrusted']
        if type(untrusted) is not bool or (result['status'] == 'SUCCESS' and untrusted):
            raise ValueError('invalid response_untrusted')
        result['response_untrusted'] = untrusted
    issues = raw.get('tool_issues')
    if issues is not None:
        if (not isinstance(issues, dict) or set(issues) != {'denied', 'failed'}
                or any(type(value) is not int or value < 0 for value in issues.values())):
            raise ValueError('invalid tool issues')
        result['tool_issues'] = dict(issues)
    detail = raw.get('detail')
    if detail is not None:
        if not isinstance(detail, dict) or not _safe_detail_value(detail):
            raise ValueError('invalid detail')
        result['detail'] = dict(detail)
    if 'quota' in raw and raw['quota'] is not None:
        quota = raw['quota']
        if (not isinstance(quota, dict) or set(quota) != {'remaining_fraction', 'quota_group'}
                or (quota['remaining_fraction'] is not None
                    and (type(quota['remaining_fraction']) not in (int, float)
                         or not math.isfinite(quota['remaining_fraction'])
                         or not 0 <= quota['remaining_fraction'] <= 1))
                or (quota['quota_group'] is not None and not isinstance(quota['quota_group'], str))):
            raise ValueError('invalid quota')
        result['quota'] = dict(quota)
    if 'quota_warning' in raw:
        if type(raw['quota_warning']) is not bool:
            raise ValueError('invalid quota_warning')
        result['quota_warning'] = raw['quota_warning']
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
            raise CliWorkerError('MODEL_QUOTA_EXHAUSTED', detail=_quota_detail(catalog, selected[0]))
        preflight_quota = {'remaining_fraction': remaining, 'quota_group': selected[0].get('quota_group')}
        baseline = _fingerprints(workspace, payload)
        can_write = any(cap in caps for cap in _WRITE_CAPS) and bool(payload['write_paths'])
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
                    shared_lock = _admission_lock_base(home)
                    with ct_storage.locked(shared_lock, stop_at=Path(shared_lock.anchor)):
                        with store.transaction() as connection:
                            current = store.activation(connection, owner)
                            if not current['enabled'] or current['epoch'] != initial['epoch']:
                                raise CliWorkerError('ACTIVATION_CHANGED')
                            if _resume(store, connection, owner, payload) != conversation:
                                raise CliWorkerError('RESUME_SESSION_UNVERIFIED')
                            if _fingerprints(workspace, payload) != baseline:
                                raise CliWorkerError('BASELINE_CHANGED')
                            _reserve_workspace(connection, home, store, owner, payload,
                                               {'baseline': baseline,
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
                        if not started:
                            _LeaseRegistry(home).delete(owner[0], run_id, store.path)
                        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                            raise
                        return _with_quota(
                            {'run_id': run_id, 'status': 'ERROR' if stopped or not started else 'UNKNOWN',
                             'reason': reason, 'requires_ack': started, 'requested_model': payload['model'],
                             'baseline': baseline},
                            preflight_quota,
                        )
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
                                    guarantees, executable=executable, env=env, quota=preflight_quota)
    except _STATE_FAILURES:
        if not reservation_written:
            raise
        return _with_quota(
            {'run_id': run_id, 'status': 'UNKNOWN', 'reason': 'STATE_UNAVAILABLE',
             'requested_model': payload['model'], 'requires_ack': True, 'baseline': baseline},
            preflight_quota,
        )


def _wait_for_result(handle, adapter, store, workspace, payload, baseline, conversation, guarantees,
                     *, executable=None, env=None, quota=None):
    quota_info = quota or {'remaining_fraction': None, 'quota_group': None}
    run_id = payload['run_id']
    try:
        capture = handle.wait(payload['timeout_seconds'])
    except BaseException as exc:
        with store.transaction() as connection:
            store.finish(connection, run_id, stopped=False, reason='PROCESS_WAIT_FAILED')
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return _with_quota(
            {'run_id': run_id, 'status': 'UNKNOWN', 'reason': 'PROCESS_WAIT_FAILED',
             'requested_model': payload['model'], 'requires_ack': True, 'baseline': baseline},
            quota_info,
        )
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
        if result.get('status') == 'ERROR' and result.get('reason') == 'CLI_FAILED' and executable is not None:
            exhausted, quota_detail = _recheck_quota_exhausted(adapter, executable, workspace, env, payload['model'])
            if exhausted:
                result['reason'] = 'MODEL_QUOTA_EXHAUSTED'
                if quota_detail is not None:
                    result['detail'] = quota_detail
        with store.transaction() as connection:
            store.finish(connection, run_id, stopped=stopped, reason=result['reason'],
                         conversation_id=result.get('conversation_id'))
    return _with_quota(
        dict(result, run_id=run_id, requires_ack=True, baseline=baseline,
             workspace=str(workspace), reservation='EXCLUSIVE', guarantees=dict(guarantees)),
        quota_info,
    )


def _ack_metadata(raw, *, read_limit=512):
    metadata = json.loads(raw) if isinstance(raw, str) else None
    if not isinstance(metadata, dict):
        raise StateError('STATE_UNAVAILABLE')
    scope, baseline = metadata.get('scope'), metadata.get('baseline')
    if (not isinstance(scope, dict) or scope.keys() != set(_SCOPE_FIELDS)
            or not isinstance(baseline, dict) or baseline.keys() != {'head', 'inputs'}):
        raise StateError('STATE_UNAVAILABLE')
    paths = {path for key in _SCOPE_FIELDS for path in _paths(
        scope[key], key, max_paths=read_limit if key == 'read_paths' else 512)}
    head, inputs = baseline['head'], baseline['inputs']
    if ((head is not None and (not isinstance(head, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', head)))
            or not isinstance(inputs, dict) or inputs.keys() != paths
            or any(not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}|ABSENT', value)
                   for value in inputs.values())):
        raise StateError('STATE_UNAVAILABLE')
    return scope, baseline, metadata.get('job_identity')


def _ack(home, store, workspace, owner, payload):
    if not isinstance(payload, dict) or set(payload) != {'run_id', 'evidence'}:
        raise CliWorkerError('INVALID_PAYLOAD', detail={'required': ['run_id', 'evidence']})
    if not _identifier(payload['run_id']):
        raise CliWorkerError('INVALID_PAYLOAD', detail={'field': 'run_id',
                             'constraint': 'identifier matching [A-Za-z0-9][A-Za-z0-9._-]{0,127}'})
    evidence = payload['evidence']
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 8192 or '\x00' in evidence:
        raise CliWorkerError('INVALID_PAYLOAD',
                             detail={'field': 'evidence', 'constraint': 'non-empty string up to 8192 chars without NUL'})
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
            observed = _fingerprints(workspace, scope, observe=True)
            with store.transaction() as connection:
                store.acknowledge(connection, run_id, evidence, observed)
            _LeaseRegistry(home).delete(owner[0], run_id, store.path)
            return {'status': 'ACKNOWLEDGED', 'run_id': run_id, 'requires_ack': False,
                    'baseline': baseline, 'observed': observed}
    except CliWorkerError as exc:
        if owned_active and not exc.requires_ack:
            raise CliWorkerError(exc.reason, requires_ack=True, run_id=run_id,
                                 detail=exc.detail, hint=exc.hint) from None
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
    if provider == 'dot':
        return adapter.execute(operation, payload, workspace=workspace, owner=owner, store=store,
                               lock_base=lock_base, env=_dot_environment(cfg, env, home, workspace),
                               home=home, source_root=source_root)
    if operation == 'ack':
        return _ack(home, store, workspace, owner, payload)
    if operation == 'run':
        return _run(env, home, adapter, lock_base, workspace, owner, store, payload, source_root)
    if operation == 'inspect':
        if payload not in (None, {}):
            raise CliWorkerError('INVALID_PAYLOAD', detail={'constraint': 'inspect takes no payload'})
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
