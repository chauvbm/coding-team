"""Managed Codex-to-Dot batches over the official Codex terminal."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from uuid import uuid4

import ct_cli_workers as workers
import ct_storage
from ct_cli_worker_state import StateError
from ct_dot_batch import (BatchError, REASONING_EFFORT, WORKER_MODEL, parse_batch_reply, render_batch_prompt,
                          summarize_batch_execution)
from ct_dot_review import ReviewError, dispatch


_PATH_FIELDS = ('read_paths', 'write_paths', 'test_paths', 'check_outputs')
_ITEM_FIELDS = {'item_id', 'variant', 'prompt', *_PATH_FIELDS}
_REQUIRED_FIELDS = {'item_id', 'variant', 'prompt', 'read_paths', 'write_paths'}


def find_executable(workspace, env, home):
    override = env.get('CODING_TEAM_DOT_CODEX_EXE')
    local = Path(env.get('LOCALAPPDATA') or home / 'AppData' / 'Local')
    bundle = local / 'OpenAI' / 'Codex' / 'bin'
    candidates = [Path(override)] if override else list(bundle.glob('*/codex.exe'))
    found = []
    for candidate in candidates:
        if not candidate.is_absolute() or candidate.name.lower() != 'codex.exe':
            continue
        try:
            ct_storage.reject_links(candidate, Path(candidate.anchor))
            executable = candidate.resolve(strict=True)
            if (executable.is_file() and not executable.is_relative_to(workspace)
                    and not any(part.casefold().startswith('cli2api') for part in executable.parts)):
                found.append((executable.stat().st_mtime_ns, executable))
        except (OSError, ct_storage.LinkedPathError):
            continue
    if not found:
        raise workers.CliWorkerError('DOT_CODEX_EXECUTABLE_UNAVAILABLE')
    return max(found)[1]


def _assignment(payload, workspace, source_root):
    if (not isinstance(payload, dict) or not {'run_id', 'items'} <= payload.keys()
            or payload.keys() - {'run_id', 'items', 'timeout_seconds'}
            or not workers._identifier(payload['run_id'])
            or not isinstance(payload['items'], list) or not 1 <= len(payload['items']) <= 6):
        raise workers.CliWorkerError('INVALID_PAYLOAD')
    timeout = payload.get('timeout_seconds', 600)
    if type(timeout) is not int or not 1 <= timeout <= 600:
        raise workers.CliWorkerError('INVALID_PAYLOAD')

    used_ids, prior_access, prior_writes = set(), set(), set()
    scope = {key: set() for key in _PATH_FIELDS}
    items, canonical = [], []
    for item in payload['items']:
        if (not isinstance(item, dict) or not _REQUIRED_FIELDS <= item.keys()
                or item.keys() - _ITEM_FIELDS or not workers._identifier(item['item_id'])
                or item['item_id'] in used_ids):
            raise workers.CliWorkerError('INVALID_ASSIGNMENT')
        item_id = item['item_id']
        used_ids.add(item_id)
        raw = {key: value for key, value in item.items() if key != 'item_id'}
        raw.update(run_id=payload['run_id'], work_item_id=item_id, model=WORKER_MODEL)
        assignment, _, caps = workers._assignment(raw, source_root)
        access = {os.path.normcase(path) for key in _PATH_FIELDS for path in assignment[key]}
        writes = {os.path.normcase(path) for key in ('write_paths', 'check_outputs') for path in assignment[key]}
        if writes & prior_access or access & prior_writes:
            raise workers.CliWorkerError('DOT_ITEM_SCOPE_OVERLAP')
        prior_access.update(access)
        prior_writes.update(writes)
        for key in _PATH_FIELDS:
            scope[key].update(assignment[key])
        contract = {'workspace': workspace.as_posix(), 'variant': assignment['variant'],
                    **{key: assignment[key] for key in _PATH_FIELDS}}
        canonical.append({'item_id': item_id, 'variant': assignment['variant'], 'prompt': assignment['prompt'],
                          **{key: assignment[key] for key in _PATH_FIELDS}})
        task = ('Follow only this assignment within the declared workspace. Read and write only the '
                'corresponding declared files. Preserve other changes. Do not stage, commit, or push. '
                'If the local workspace or a required tool is unavailable, report that fact. '
                'Return a final evidence summary in at most 400 characters.\nCapabilities: '
                + ', '.join(caps) + '\nScope: ' + json.dumps(contract, ensure_ascii=False)
                + '\nTask:\n' + assignment['prompt'])
        items.append({'item_id': item_id, 'prompt': task})
    payload_hash = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode('ascii')).hexdigest()
    return ({'batch_id': payload['run_id'], 'items': items},
            {key: sorted(paths) for key, paths in scope.items()}, payload_hash, timeout)


def _git_status(workspace):
    candidate = shutil.which('git')
    if candidate is None or not Path(candidate).is_absolute():
        raise workers.CliWorkerError('DOT_WRITES_REQUIRE_GIT')
    git = Path(candidate).resolve()
    if git.is_relative_to(workspace):
        raise workers.CliWorkerError('DOT_WRITES_REQUIRE_GIT')
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    try:
        result = subprocess.run([str(git), '-C', str(workspace), 'status', '--porcelain=v1',
                                 '-z', '--untracked-files=all', '--ignored=matching', '--no-renames'], env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=True)
        return result.stdout.decode('utf-8').split('\0')[:-1]
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise workers.CliWorkerError('DOT_GIT_STATUS_UNAVAILABLE') from None


def _unassigned_changes(workspace, entries, allowed):
    changes = {}
    for entry in entries:
        path = entry[3:]
        if entry[:3] in (' M ', ' D ', '?? ', '!! ') and path in allowed:
            continue
        if entry.startswith('!! ') and path.endswith('/'):
            changes[entry] = 'IGNORED'
            continue
        workers._paths([path])
        target = workspace / path
        ct_storage.reject_links(target, workspace)
        if not target.exists():
            changes[entry] = 'ABSENT'
            continue
        if not stat.S_ISREG(target.stat().st_mode):
            raise workers.CliWorkerError('DOT_GIT_STATUS_UNAVAILABLE')
        with target.open('rb') as stream:
            changes[entry] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return changes


def _reserved_metadata(row):
    metadata = row['metadata']
    if not isinstance(metadata, dict) or type(metadata.get('submitted')) is not bool:
        raise StateError('STATE_UNAVAILABLE')
    return metadata


def _owned_run(store, connection, run_id, owner):
    row = store.run(connection, run_id) if connection is not None else None
    if row is None:
        raise workers.CliWorkerError('RUN_NOT_FOUND')
    if tuple(row[key] for key in ('platform', 'chat', 'workspace', 'provider')) != owner:
        raise workers.CliWorkerError('RUN_OWNER_MISMATCH')
    return row


@contextmanager
def _run_lock(store, run_id):
    path = store.run_lock(run_id)
    ct_storage.reject_links(path.with_name(path.name + '.lock'), Path(path.anchor))
    entered = False
    try:
        with ct_storage.locked(path, timeout=0):
            entered = True
            yield
    except TimeoutError:
        if not entered:
            raise workers.CliWorkerError('RUN_ACTIVE', requires_ack=True, run_id=run_id) from None
        raise


@contextmanager
def _authorize_send(store, lock_base, owner, run_id, epoch):
    # Hold the activation lock across the only Enter that can submit the assignment.
    with ct_storage.locked(lock_base):
        with store.transaction() as connection:
            if store.activation(connection, owner) != {'enabled': True, 'epoch': epoch}:
                raise workers.CliWorkerError('WORKER_ACTIVATION_CHANGED')
            _owned_run(store, connection, run_id, owner)
            store.mark_dot_submitting(connection, run_id)
        yield


def _finish(store, run_id, *, confirmed, reason):
    with store.transaction() as connection:
        metadata = _reserved_metadata(store.run(connection, run_id))
        submitted = metadata['submitted']
        store.finish(connection, run_id, stopped=confirmed or not submitted,
                     reason=reason, not_started=not submitted)
    return submitted


def _reserve(store, lock_base, owner, run_id, initial, workspace, scope, digest, request_id):
    reserved = False
    try:
        with ct_storage.locked(lock_base):
            with store.transaction() as connection:
                if store.activation(connection, owner) != initial:
                    raise workers.CliWorkerError('WORKER_ACTIVATION_CHANGED')
                if store.provider_busy(connection, 'dot'):
                    raise workers.CliWorkerError('DOT_ROOM_BUSY')
                baseline = workers._fingerprints(workspace, scope)
                entries = _git_status(workspace) if baseline['head'] is not None else []
                if any(entry[0] not in ' ?!' for entry in entries):
                    raise workers.CliWorkerError('DOT_REQUIRES_UNSTAGED_WORKSPACE')
                if (scope['write_paths'] or scope['check_outputs']) and (
                        baseline['head'] is None or any(not entry.startswith('!! ') for entry in entries)):
                    raise workers.CliWorkerError('DOT_WRITES_REQUIRE_CLEAN_GIT')
                metadata = {'scope': scope, 'baseline': baseline, 'batch_digest': digest,
                            'unassigned_changes': _unassigned_changes(workspace, entries, ()),
                            'request_id': request_id, 'submitted': False}
                store.reserve(connection, owner, {'run_id': run_id, 'work_item_id': run_id,
                                                  'variant': 'dot-batch', 'model': WORKER_MODEL}, metadata)
                reserved = True
    except workers._STATE_FAILURES:
        if reserved:
            raise workers.CliWorkerError('STATE_UNAVAILABLE', run_id=run_id, requires_ack=True) from None
        raise
    return metadata


def _run(payload, *, workspace, owner, store, lock_base, env, home, source_root, reconcile):
    batch, scope, digest, timeout = _assignment(payload, workspace, source_root)
    run_id = batch['batch_id']
    if not reconcile:
        # Read activation before creating a run lock or touching CLI dependencies.
        with store.transaction(create=False) as connection:
            initial = store.activation(connection, owner)
            if not initial['enabled']:
                raise workers.CliWorkerError('WORKER_OFF')
    with _run_lock(store, run_id):
        if reconcile:
            with store.transaction(create=False) as connection:
                row = _owned_run(store, connection, run_id, owner)
                metadata = _reserved_metadata(row)
                if metadata['batch_digest'] != digest:
                    raise workers.CliWorkerError('DOT_RECONCILE_ASSIGNMENT_MISMATCH')
                if row['state'] not in ('RUNNING', 'UNKNOWN', 'NEEDS_ACK'):
                    raise workers.CliWorkerError('DOT_NO_PENDING_REPLY')
            if not metadata['submitted']:
                _finish(store, run_id, confirmed=False, reason='DOT_NOT_SUBMITTED')
                return {'status': 'ERROR', 'reason': 'DOT_NOT_SUBMITTED', 'requires_ack': False,
                        'delivery': 'not_sent', 'run_id': run_id}
            request_id = metadata['request_id']
            prompt = ''
        else:
            request_id = uuid4().hex[:16]
            try:
                prompt = render_batch_prompt(batch, request_id)
            except BatchError:
                raise workers.CliWorkerError('DOT_INVALID_BATCH') from None
        try:
            executable = find_executable(workspace, env, home)
        except workers.CliWorkerError as exc:
            if reconcile:
                raise workers.CliWorkerError(exc.reason, run_id=run_id, requires_ack=True) from None
            raise
        if not reconcile:
            metadata = _reserve(store, lock_base, owner, run_id, initial, workspace, scope, digest, request_id)
            authorize_send = lambda: _authorize_send(store, lock_base, owner, run_id, initial['epoch'])
        else:
            authorize_send = None

        response = {'run_id': run_id, 'request_id': request_id,
                    'delivery': 'unknown' if reconcile else 'not_sent',
                    'workspace': str(workspace), 'baseline': metadata['baseline'],
                    'runtime_evidence': 'not_exposed_in_dot_terminal',
                    'guarantees': {'write_scope': 'ADVISORY', 'coordination_only': 'ADVISORY'}}
        try:
            try:
                raw = dispatch(executable, prompt, request_id, timeout, response, workspace=workspace,
                               env=env, batch_id=run_id, reconcile=reconcile, authorize_send=authorize_send)
                result = parse_batch_reply(raw, batch, allow_legacy_timing=reconcile)
            except (ReviewError, BatchError, workers.CliWorkerError, KeyboardInterrupt) as exc:
                reason = workers._adapter_failure(exc, 'DOT_REPLY_INVALID' if isinstance(exc, BatchError)
                                                  else 'DOT_TRANSPORT_INCOMPLETE')
                submitted = reconcile or _finish(store, run_id, confirmed=False, reason=reason)
                return dict(response, status='UNKNOWN' if submitted else 'ERROR',
                            reason=reason, requires_ack=submitted)

            confirmed = not any(item['error'] and item['error']['code'] == 'task_state_unknown'
                                for item in result['items'])
            reason = None if confirmed else 'DOT_ITEM_STATE_UNKNOWN'
            _finish(store, run_id, confirmed=confirmed, reason=reason)
        except workers._STATE_FAILURES:
            return dict(response, status='UNKNOWN', reason='STATE_UNAVAILABLE', requires_ack=True)
        return dict(response, status='NEEDS_ACK' if confirmed else 'UNKNOWN', reason=reason,
                    delivery='confirmed', requires_ack=True, batch=result,
                    execution_evidence=summarize_batch_execution(result))


def _ack(payload, workspace, owner, store):
    if (not isinstance(payload, dict) or payload.keys() != {'run_id', 'evidence'}
            or not workers._identifier(payload['run_id']) or not isinstance(payload['evidence'], str)
            or not payload['evidence'].strip() or '\x00' in payload['evidence'] or len(payload['evidence']) > 8192):
        raise workers.CliWorkerError('INVALID_PAYLOAD')
    run_id = payload['run_id']
    with _run_lock(store, run_id):
        with store.transaction(create=False) as connection:
            row = _owned_run(store, connection, run_id, owner)
        if row['state'] != 'NEEDS_ACK' or not row['stopped']:
            raise workers.CliWorkerError('DOT_RUN_NOT_READY_FOR_ACK', run_id=run_id,
                                         requires_ack=row['state'] in ('RUNNING', 'UNKNOWN', 'NEEDS_ACK'))
        try:
            scope, baseline, _ = workers._ack_metadata(json.dumps(row['metadata']))
            observed = workers._fingerprints(workspace, scope)
            allowed = scope['write_paths'] + scope['check_outputs']
            entries = _git_status(workspace) if observed['head'] is not None else []
            if (observed['head'] != baseline['head']
                    or _unassigned_changes(workspace, entries, allowed) != row['metadata'].get('unassigned_changes', {})):
                raise workers.CliWorkerError('DOT_OUT_OF_SCOPE_CHANGES')
            if any(observed['inputs'][path] != digest for path, digest in baseline['inputs'].items()
                   if path not in allowed):
                raise workers.CliWorkerError('DOT_READ_SCOPE_CHANGED')
            with store.transaction() as connection:
                store.acknowledge(connection, run_id, payload['evidence'], observed)
        except workers.CliWorkerError as exc:
            raise workers.CliWorkerError(exc.reason, run_id=run_id, requires_ack=True) from None
        except workers._STATE_FAILURES:
            raise workers.CliWorkerError('STATE_UNAVAILABLE', run_id=run_id, requires_ack=True) from None
    return {'status': 'ACKNOWLEDGED', 'run_id': run_id, 'requires_ack': False,
            'baseline': baseline, 'observed': observed}


def execute(operation, payload, *, workspace, owner, store, lock_base, env, home, source_root):
    if operation == 'inspect':
        if payload not in (None, {}):
            raise workers.CliWorkerError('INVALID_PAYLOAD')
        executable = find_executable(workspace, env, home)
        return {'provider': 'dot', 'executable': str(executable), 'workspace': str(workspace),
                'requested_model': WORKER_MODEL, 'requested_reasoning_effort': REASONING_EFFORT,
                'availability_verified': False}
    if operation == 'ack':
        return _ack(payload, workspace, owner, store)
    if operation in ('run', 'reconcile'):
        return _run(payload, workspace=workspace, owner=owner, store=store, lock_base=lock_base,
                    env=env, home=home, source_root=source_root, reconcile=operation == 'reconcile')
    raise workers.CliWorkerError('INVALID_OPERATION')
