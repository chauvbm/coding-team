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
from ct_cli_worker_state import DOT_LEASE_SECONDS, StateError, dot_lease_remaining
from ct_dot_batch import (BatchError, REASONING_EFFORT, WORKER_MODEL, parse_batch_reply, render_batch_prompt,
                          parse_followup_reply, render_followup_prompt, summarize_batch_execution,
                          valid_worker_settings)
from ct_dot_review import ReviewError, dispatch


_PATH_FIELDS = ('read_paths', 'write_paths', 'test_paths', 'check_outputs')
_ITEM_FIELDS = {'item_id', 'variant', 'prompt', 'read_roots', *_PATH_FIELDS}
_REQUIRED_FIELDS = {'item_id', 'variant', 'prompt', 'read_paths', 'write_paths'}
_LEGACY_SETTINGS = {'model': WORKER_MODEL, 'reasoning_effort': REASONING_EFFORT}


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
            or payload.keys() - {'run_id', 'items', 'timeout_seconds', 'resume_run_id'}
            or not workers._identifier(payload['run_id'])
            or not isinstance(payload['items'], list) or not 1 <= len(payload['items']) <= 6):
        raise workers.CliWorkerError('INVALID_PAYLOAD')
    resume_run_id = payload.get('resume_run_id')
    if 'resume_run_id' in payload and (not workers._identifier(resume_run_id) or resume_run_id == payload['run_id']):
        raise workers.CliWorkerError('INVALID_PAYLOAD')
    timeout = payload.get('timeout_seconds', DOT_LEASE_SECONDS)
    if type(timeout) is not int or not 1 <= timeout <= DOT_LEASE_SECONDS:
        raise workers.CliWorkerError('INVALID_PAYLOAD')

    used_ids, prior_access, prior_writes, prior_roots = set(), set(), set(), set()
    read_roots = set()
    scope = {key: set() for key in _PATH_FIELDS}
    items, canonical, contracts = [], [], {}
    for item in payload['items']:
        if (not isinstance(item, dict) or not _REQUIRED_FIELDS <= item.keys()
                or item.keys() - _ITEM_FIELDS or not workers._identifier(item['item_id'])
                or item['item_id'] in used_ids):
            raise workers.CliWorkerError('INVALID_ASSIGNMENT')
        item_id = item['item_id']
        used_ids.add(item_id)
        roots = workers._paths(item.get('read_roots', []), max_paths=None, allow_root=True)
        normalized_roots = set(map(os.path.normcase, roots))
        if len(roots) != len(normalized_roots):
            raise workers.CliWorkerError('INVALID_ASSIGNMENT')
        raw = {key: value for key, value in item.items() if key not in ('item_id', 'read_roots')}
        # The shared validator requires a model, but the run owns Dot's actual settings.
        raw.update(run_id=payload['run_id'], work_item_id=item_id, model='dot')
        assignment, _, caps = workers._assignment(raw, source_root, read_limit=None, allow_review_outputs=True)
        access = {os.path.normcase(path) for key in _PATH_FIELDS for path in assignment[key]}
        writes = {os.path.normcase(path) for key in ('write_paths', 'check_outputs') for path in assignment[key]}
        if (writes & prior_access or access & prior_writes
                or _writes_in_roots(writes, prior_roots) or _writes_in_roots(prior_writes, normalized_roots)):
            raise workers.CliWorkerError('DOT_ITEM_SCOPE_OVERLAP')
        prior_access.update(access)
        prior_writes.update(writes)
        prior_roots.update(normalized_roots)
        read_roots.update(roots)
        for key in _PATH_FIELDS:
            scope[key].update(assignment[key])
        paths = {key: assignment[key] for key in _PATH_FIELDS}
        if roots:
            paths['read_roots'] = roots
        contract = {'workspace': workspace.as_posix(), 'variant': assignment['variant'], **paths}
        contracts[item_id] = {'variant': assignment['variant'],
                              **{key: sorted(assignment[key]) for key in _PATH_FIELDS},
                              'read_roots': sorted(roots)}
        canonical.append({'item_id': item_id, 'variant': assignment['variant'], 'prompt': assignment['prompt'], **paths})
        task = ('Work from the absolute workspace in Scope. Follow the role capabilities and use only the declared '
                'read and write scope.\nCapabilities: '
                + ', '.join(caps) + '\nScope: ' + json.dumps(contract, ensure_ascii=False)
                + '\nTask:\n' + assignment['prompt'])
        items.append({'item_id': item_id, 'prompt': task})
    bound = canonical if resume_run_id is None else {'resume_run_id': resume_run_id, 'items': canonical}
    payload_hash = hashlib.sha256(json.dumps(bound, sort_keys=True).encode('ascii')).hexdigest()
    for key in _PATH_FIELDS:
        if key != 'read_paths':
            workers._paths(sorted(scope[key]))
    return ({'batch_id': payload['run_id'], 'items': items},
            {key: sorted(paths) for key, paths in scope.items()}, sorted(read_roots), payload_hash, timeout, contracts)


def _writes_in_roots(writes, roots):
    if '.' in roots:
        return bool(writes)
    for path in map(Path, writes):
        if roots.intersection(str(parent) for parent in (path, *path.parents)):
            return True
        if any(path in Path(root).parents for root in roots):
            return True
    return False


def _git_entries(workspace, no_git, failed, *args):
    candidate = shutil.which('git')
    if candidate is None or not Path(candidate).is_absolute():
        raise workers.CliWorkerError(no_git)
    git = Path(candidate).resolve()
    if git.is_relative_to(workspace):
        raise workers.CliWorkerError(no_git)
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    try:
        result = subprocess.run([str(git), '-C', str(workspace), *args], env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=True)
        return result.stdout.decode('utf-8').split('\0')[:-1]
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise workers.CliWorkerError(failed) from None


def _git_status(workspace):
    return _git_entries(workspace, 'DOT_WRITES_REQUIRE_GIT', 'DOT_GIT_STATUS_UNAVAILABLE', 'status', '--porcelain=v1', '-z',
                        '--untracked-files=all', '--ignored=matching', '--no-renames')


def _expand_read_scope(workspace, roots, read_paths, *, require_directories=True):
    if not roots:
        return read_paths
    paths = set(read_paths)
    if not (workspace / '.git').exists():
        raise workers.CliWorkerError('DOT_READ_ROOTS_REQUIRE_GIT')
    for root in roots:
        directory = workspace / root
        try:
            ct_storage.reject_links(directory, workspace)
            if require_directories and not directory.is_dir():
                raise workers.CliWorkerError('DOT_INVALID_READ_ROOT')
        except (OSError, ct_storage.LinkedPathError):
            raise workers.CliWorkerError('DOT_INVALID_READ_ROOT') from None
    entries = _git_entries(workspace, 'DOT_READ_ROOTS_REQUIRE_GIT', 'DOT_GIT_READ_SCOPE_UNAVAILABLE',
                           '--literal-pathspecs', 'ls-files', '--cached', '--stage', '-z', '--', *roots)
    unmatched = set(roots)
    for entry in entries:
        header, _, name = entry.partition('\t')
        fields = header.split()
        if len(fields) != 3 or not name:
            raise workers.CliWorkerError('DOT_GIT_READ_SCOPE_UNAVAILABLE')
        mode, _, stage = fields
        if stage != '0':
            raise workers.CliWorkerError('DOT_REQUIRES_UNSTAGED_WORKSPACE')
        if mode not in ('100644', '100755'):
            continue
        workers._paths([name])
        paths.add(name)
        unmatched.difference_update(parent.as_posix() for parent in Path(name).parents)
    if unmatched:
        raise workers.CliWorkerError('DOT_INVALID_READ_ROOT')
    if len(paths) != len({os.path.normcase(path) for path in paths}):
        raise workers.CliWorkerError('INVALID_ASSIGNMENT')
    return sorted(paths)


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


def _filter_changes(changes, allowed):
    return {entry: digest for entry, digest in changes.items()
            if not (entry[:3] in (' M ', ' D ', '?? ', '!! ') and entry[3:] in allowed)}


def _reserved_metadata(row):
    metadata = row['metadata']
    if not isinstance(metadata, dict) or type(metadata.get('submitted')) is not bool:
        raise StateError('STATE_UNAVAILABLE')
    return metadata


def _check_settings(settings):
    if (not isinstance(settings, dict) or settings.keys() != {'model', 'reasoning_effort'}
            or not valid_worker_settings(settings['model'], settings['reasoning_effort'])):
        raise StateError('STATE_UNAVAILABLE')
    return settings


def _recorded_settings(row, metadata):
    # Before per-run settings were persisted, all Dot runs used this pair.
    settings = _check_settings(metadata.get('worker_settings', _LEGACY_SETTINGS))
    if row['requested_model'] != settings['model']:
        raise StateError('STATE_UNAVAILABLE')
    return settings


def _owned_run(store, connection, run_id, owner):
    row = store.run(connection, run_id) if connection is not None else None
    if row is None:
        raise workers.CliWorkerError('RUN_NOT_FOUND')
    if tuple(row[key] for key in ('platform', 'chat', 'workspace', 'provider')) != owner:
        raise workers.CliWorkerError('RUN_OWNER_MISMATCH')
    return row


def _resume_context(store, connection, owner, predecessor, contracts):
    parent = _owned_run(store, connection, predecessor, owner)
    if parent['state'] != 'ACKNOWLEDGED' or not parent['stopped']:
        raise workers.CliWorkerError('DOT_RESUME_NOT_ACKNOWLEDGED')
    metadata = _reserved_metadata(parent)
    previous_contracts, previous_items, ack = (metadata.get('item_contracts'), metadata.get('dot_items'), metadata.get('ack'))
    if (not metadata['submitted'] or not isinstance(previous_contracts, dict) or not isinstance(previous_items, dict)
            or not isinstance(ack, dict) or not isinstance(ack.get('git_changes'), dict)):
        raise workers.CliWorkerError('DOT_RESUME_UNAVAILABLE')
    continuations = {}
    for item_id, contract in contracts.items():
        if previous_contracts.get(item_id) != contract:
            raise workers.CliWorkerError('DOT_RESUME_SCOPE_MISMATCH')
        item = previous_items.get(item_id)
        if (not isinstance(item, dict) or not isinstance(item.get('task_name'), str) or not item['task_name'].strip()
                or not workers._identifier(item.get('root_batch_id'))
                or type(item.get('round')) is not int or item['round'] < 1):
            raise workers.CliWorkerError('DOT_RESUME_UNAVAILABLE')
        if store.dot_name_conflict(connection, item['task_name'], item['root_batch_id']):
            raise workers.CliWorkerError('DOT_RESUME_UNAVAILABLE')
        continuations[item_id] = {'root_batch_id': item['root_batch_id'], 'previous_batch_id': predecessor,
                                  'round': item['round'] + 1, 'task_name': item['task_name']}
    if store.dot_resume_used(connection, owner, predecessor, set(contracts)):
        raise workers.CliWorkerError('DOT_RESUME_ITEM_USED')
    # Carry the original batch's entire protected scope through a selected-item chain.
    inherited = metadata.get('guard', metadata)
    if not isinstance(inherited, dict):
        raise StateError('STATE_UNAVAILABLE')
    guard = {'scope': inherited.get('scope'), 'baseline': ack.get('guard_observed', ack.get('observed'))}
    for key in ('read_roots', 'declared_reads'):
        if key in inherited:
            guard[key] = inherited[key]
    workers._ack_metadata(json.dumps(guard), read_limit=None)
    return continuations, guard, ack['git_changes'], _recorded_settings(parent, metadata)


def _guard_observed(workspace, guard):
    _check_discovery(workspace, guard, guard['scope'], require_directories=False)
    return workers._fingerprints(workspace, guard['scope'])


def _check_resume_snapshot(workspace, guard, expected_changes):
    try:
        observed = _guard_observed(workspace, guard)
        entries = _git_status(workspace) if (workspace / '.git').exists() or observed['head'] is not None else []
        if (observed != guard['baseline'] or any(entry[0] not in ' ?!' for entry in entries)
                or _unassigned_changes(workspace, entries, ()) != expected_changes):
            raise workers.CliWorkerError('DOT_RESUME_SNAPSHOT_CHANGED')
    except (workers.CliWorkerError, OSError, ct_storage.LinkedPathError):
        raise workers.CliWorkerError('DOT_RESUME_SNAPSHOT_CHANGED') from None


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
def _authorize_send(store, lock_base, owner, run_id, epoch, workspace):
    with store.transaction(create=False) as connection:
        if store.activation(connection, owner) != {'enabled': True, 'epoch': epoch}:
            raise workers.CliWorkerError('WORKER_ACTIVATION_CHANGED')
        metadata = _reserved_metadata(_owned_run(store, connection, run_id, owner))
    if not dot_lease_remaining(metadata):
        raise workers.CliWorkerError('DOT_LEASE_EXPIRED')
    # Fingerprinting can outlast the lease. Leave admission free to move on in that case.
    if metadata.get('resume_run_id'):
        _check_resume_snapshot(workspace, metadata['guard'], metadata['all_changes'])
        if workers._fingerprints(workspace, metadata['scope']) != metadata['baseline']:
            raise workers.CliWorkerError('DOT_RESUME_SNAPSHOT_CHANGED')
    else:
        scope = metadata['scope']
        _check_discovery(workspace, metadata, scope)
        current = workers._fingerprints(workspace, scope)
        entries = _git_status(workspace) if (workspace / '.git').exists() or current['head'] is not None else []
        if (current != metadata['baseline'] or _unassigned_changes(workspace, entries, ())
                != metadata.get('all_changes', metadata['unassigned_changes'])):
            raise workers.CliWorkerError('DOT_READ_SCOPE_CHANGED')

    # Hold the activation lock across the only Enter that can submit the assignment.
    with ct_storage.locked(lock_base):
        with store.transaction() as connection:
            if store.activation(connection, owner) != {'enabled': True, 'epoch': epoch}:
                raise workers.CliWorkerError('WORKER_ACTIVATION_CHANGED')
            row = _owned_run(store, connection, run_id, owner)
            metadata = _reserved_metadata(row)
            if not dot_lease_remaining(metadata):
                raise workers.CliWorkerError('DOT_LEASE_EXPIRED')
            if metadata.get('resume_run_id') and store.dot_resume_used(
                    connection, owner, metadata['resume_run_id'], set(metadata['item_contracts']), except_run=run_id):
                raise workers.CliWorkerError('DOT_RESUME_ITEM_USED')
            store.mark_dot_submitting(connection, run_id)
        if not dot_lease_remaining(metadata):
            raise workers.CliWorkerError('DOT_LEASE_EXPIRED')
        yield


def _finish(store, home, owner, run_id, *, confirmed, reason, result=None):
    with store.transaction() as connection:
        row = _owned_run(store, connection, run_id, owner)
        metadata = _reserved_metadata(row)
        submitted = metadata['submitted']
        expired = not dot_lease_remaining(metadata)
        if expired and submitted:
            if row['state'] == 'RUNNING':
                store.finish(connection, run_id, stopped=False, reason='DOT_LEASE_EXPIRED')
            return submitted, expired
        dot_items, names = None, None
        if result is not None:
            names = [item['task_name'] for item in result['items'] if item['task_name'] is not None]
            lineage = metadata.get('continuations', {})
            dot_items = {}
            for item in result['items']:
                name, item_id = item['task_name'], item['item_id']
                if item['status'] == 'ok' and name and names.count(name) == 1:
                    prior = lineage.get(item_id, {})
                    dot_items[item_id] = {'task_name': name, 'root_batch_id': prior.get('root_batch_id', run_id),
                                          'round': prior.get('round', 1)}
        store.finish(connection, run_id, stopped=confirmed or not submitted,
                     reason=reason, not_started=not submitted, dot_items=dot_items, dot_names=names)
    if not submitted:
        workers._LeaseRegistry(home).delete(owner[0], run_id, store.path)
    return submitted, expired


def _reserve(store, home, lock_base, owner, run_id, initial, workspace, scope, read_roots, digest, request_id,
             contracts, resume_run_id, settings):
    reserved = False
    try:
        with ct_storage.locked(lock_base):
            shared_lock = workers._admission_lock_base(home)
            with ct_storage.locked(shared_lock, stop_at=Path(shared_lock.anchor)), store.transaction() as connection:
                if store.activation(connection, owner) != initial:
                    raise workers.CliWorkerError('WORKER_ACTIVATION_CHANGED')
                workers._check_dot_room(store, connection, owner)
                if resume_run_id:
                    continuations, guard, prior_changes, settings = _resume_context(
                        store, connection, owner, resume_run_id, contracts)
                    _check_resume_snapshot(workspace, guard, prior_changes)
                declared_reads = scope['read_paths']
                scope = {**scope, 'read_paths': _expand_read_scope(workspace, read_roots, declared_reads,
                                                                 require_directories=resume_run_id is None)}
                baseline = workers._fingerprints(workspace, scope)
                entries = _git_status(workspace) if (workspace / '.git').exists() or baseline['head'] is not None else []
                if any(entry[0] not in ' ?!' for entry in entries):
                    raise workers.CliWorkerError('DOT_REQUIRES_UNSTAGED_WORKSPACE')
                if not resume_run_id and (scope['write_paths'] or scope['check_outputs']) and (
                        baseline['head'] is None or any(not entry.startswith('!! ') for entry in entries)):
                    raise workers.CliWorkerError('DOT_WRITES_REQUIRE_CLEAN_GIT')
                changes = _unassigned_changes(workspace, entries, ())
                if resume_run_id:
                    expected = guard['baseline']
                    if (changes != prior_changes or baseline['head'] != expected['head']
                            or any(expected['inputs'].get(path) != value for path, value in baseline['inputs'].items())):
                        raise workers.CliWorkerError('DOT_RESUME_SNAPSHOT_CHANGED')
                allowed = set(scope['write_paths'] + scope['check_outputs'])
                metadata = {'scope': scope, 'baseline': baseline, 'batch_digest': digest,
                            'unassigned_changes': _filter_changes(changes, allowed), 'all_changes': changes,
                            'request_id': request_id, 'submitted': False, 'item_contracts': contracts,
                            'worker_settings': settings}
                if read_roots:
                    metadata.update(read_roots=read_roots, declared_reads=declared_reads)
                if resume_run_id:
                    metadata.update(resume_run_id=resume_run_id, continuations=continuations, guard=guard)
                payload = {'run_id': run_id, 'work_item_id': run_id,
                           'variant': 'dot-batch', 'model': settings['model']}
                workers._reserve_workspace(connection, home, store, owner, payload, metadata)
                reserved = True
    except workers._STATE_FAILURES:
        if reserved:
            raise workers.CliWorkerError('STATE_UNAVAILABLE', run_id=run_id, requires_ack=True) from None
        raise
    return metadata


def _check_discovery(workspace, metadata, scope, *, require_directories=True):
    roots = metadata.get('read_roots')
    if roots and _expand_read_scope(workspace, roots, metadata['declared_reads'],
                                    require_directories=require_directories) != scope['read_paths']:
        raise workers.CliWorkerError('DOT_READ_SCOPE_CHANGED')


def _run(payload, *, workspace, owner, store, lock_base, env, home, source_root, reconcile):
    batch, scope, read_roots, digest, timeout, contracts = _assignment(payload, workspace, source_root)
    run_id = batch['batch_id']
    resume_run_id = payload.get('resume_run_id')
    settings = None
    if not reconcile:
        # Read activation before creating a run lock or touching CLI dependencies.
        with store.transaction(create=False) as connection:
            initial = store.activation(connection, owner)
            if not initial['enabled']:
                raise workers.CliWorkerError('WORKER_OFF')
            if not resume_run_id:
                settings = store.dot_settings(connection, owner)
                if settings is None:
                    raise workers.CliWorkerError('DOT_AGENT_SETTINGS_REQUIRED')
                _check_settings(settings)
    with _run_lock(store, run_id):
        if reconcile:
            with store.transaction(create=False) as connection:
                row = _owned_run(store, connection, run_id, owner)
                metadata = _reserved_metadata(row)
                if metadata['batch_digest'] != digest:
                    raise workers.CliWorkerError('DOT_RECONCILE_ASSIGNMENT_MISMATCH')
                if row['state'] not in ('RUNNING', 'UNKNOWN', 'NEEDS_ACK'):
                    raise workers.CliWorkerError('DOT_NO_PENDING_REPLY')
                if not dot_lease_remaining(metadata):
                    raise workers.CliWorkerError('DOT_LEASE_EXPIRED', run_id=run_id)
            if not metadata['submitted']:
                _finish(store, home, owner, run_id, confirmed=False, reason='DOT_NOT_SUBMITTED')
                return {'status': 'ERROR', 'reason': 'DOT_NOT_SUBMITTED', 'requires_ack': False,
                        'delivery': 'not_sent', 'run_id': run_id}
            try:
                settings = _recorded_settings(row, metadata)
            except StateError:
                raise workers.CliWorkerError('STATE_UNAVAILABLE', run_id=run_id, requires_ack=True) from None
            request_id = metadata['request_id']
            prompt = ''
        else:
            request_id = uuid4().hex[:16]
            try:
                prompt = None if resume_run_id else render_batch_prompt(batch, request_id, **settings)
            except BatchError:
                raise workers.CliWorkerError('DOT_INVALID_BATCH') from None
        try:
            executable = find_executable(workspace, env, home)
        except workers.CliWorkerError as exc:
            if reconcile:
                raise workers.CliWorkerError(exc.reason, run_id=run_id, requires_ack=True) from None
            raise
        if not reconcile:
            metadata = _reserve(store, home, lock_base, owner, run_id, initial, workspace, scope, read_roots,
                                digest, request_id, contracts, resume_run_id, settings)
            settings = metadata['worker_settings']
            if resume_run_id:
                try:
                    prompt = render_followup_prompt(batch, request_id, metadata['continuations'], **settings)
                except BatchError:
                    _finish(store, home, owner, run_id, confirmed=False, reason='DOT_INVALID_BATCH')
                    raise workers.CliWorkerError('DOT_INVALID_BATCH') from None
            authorize_send = lambda: _authorize_send(store, lock_base, owner, run_id, initial['epoch'], workspace)
        else:
            authorize_send = None

        response = {'run_id': run_id, 'request_id': request_id,
                    'lease_expires_at': metadata['lease_expires_at'],
                    'delivery': 'unknown' if reconcile else 'not_sent',
                    'workspace': str(workspace), 'baseline': metadata['baseline'],
                    'requested_model': settings['model'], 'requested_reasoning_effort': settings['reasoning_effort'],
                    'runtime_evidence': 'not_exposed_in_dot_terminal',
                    'guarantees': {'write_scope': 'ADVISORY', 'coordination_only': 'ADVISORY', 'read_scope': 'ADVISORY'}}
        try:
            try:
                remaining = dot_lease_remaining(metadata)
                if not remaining:
                    raise workers.CliWorkerError('DOT_LEASE_EXPIRED')
                raw = dispatch(executable, prompt, request_id, min(timeout, remaining), response, workspace=workspace,
                               env=env, batch_id=run_id, reconcile=reconcile, authorize_send=authorize_send)
                if resume_run_id:
                    result = parse_followup_reply(raw, batch, metadata.get('continuations', {}), **settings)
                else:
                    result = parse_batch_reply(raw, batch, allow_legacy_timing=reconcile, **settings)
            except (ReviewError, BatchError, workers.CliWorkerError, KeyboardInterrupt) as exc:
                reason = workers._adapter_failure(exc, 'DOT_REPLY_INVALID' if isinstance(exc, BatchError)
                                                  else 'DOT_TRANSPORT_INCOMPLETE')
                if reconcile:
                    submitted, expired = True, not dot_lease_remaining(metadata)
                else:
                    submitted, expired = _finish(store, home, owner, run_id, confirmed=False, reason=reason)
                return dict(response, status='UNKNOWN' if submitted else 'ERROR',
                            reason='DOT_LEASE_EXPIRED' if expired else reason, requires_ack=submitted and not expired)

            confirmed = not any(item['error'] and item['error']['code'] == 'task_state_unknown'
                                for item in result['items'])
            reason = None if confirmed else 'DOT_ITEM_STATE_UNKNOWN'
            submitted, expired = _finish(store, home, owner, run_id, confirmed=confirmed, reason=reason, result=result)
            if expired:
                return dict(response, status='UNKNOWN' if submitted else 'ERROR',
                            reason='DOT_LEASE_EXPIRED', requires_ack=False)
        except workers._STATE_FAILURES:
            return dict(response, status='UNKNOWN', reason='STATE_UNAVAILABLE', requires_ack=True)
        return dict(response, status='NEEDS_ACK' if confirmed else 'UNKNOWN', reason=reason,
                    delivery='confirmed', requires_ack=True, batch=result,
                    execution_evidence=summarize_batch_execution(result))


def _ack(payload, workspace, owner, store, home):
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
                                         requires_ack=row['state'] in ('RUNNING', 'UNKNOWN', 'NEEDS_ACK')
                                         and bool(dot_lease_remaining(row['metadata'])))
        try:
            scope, baseline, _ = workers._ack_metadata(json.dumps(row['metadata']), read_limit=None)
            _check_discovery(workspace, row['metadata'], scope, require_directories=False)
            observed = workers._fingerprints(workspace, scope)
            allowed = set(scope['write_paths'] + scope['check_outputs'])
            entries = _git_status(workspace) if (workspace / '.git').exists() or observed['head'] is not None else []
            changes = _unassigned_changes(workspace, entries, ())
            if (observed['head'] != baseline['head']
                    or _filter_changes(changes, allowed) != row['metadata'].get('unassigned_changes', {})):
                raise workers.CliWorkerError('DOT_OUT_OF_SCOPE_CHANGES')
            if any(observed['inputs'][path] != digest for path, digest in baseline['inputs'].items()
                   if path not in allowed):
                raise workers.CliWorkerError('DOT_READ_SCOPE_CHANGED')
            guard_observed = None
            guard = row['metadata'].get('guard')
            if guard:
                try:
                    guard_observed = _guard_observed(workspace, guard)
                except (workers.CliWorkerError, OSError, ct_storage.LinkedPathError):
                    raise workers.CliWorkerError('DOT_OUT_OF_SCOPE_CHANGES') from None
                if (guard_observed['head'] != guard['baseline']['head']
                        or any(guard_observed['inputs'][path] != value
                               for path, value in guard['baseline']['inputs'].items() if path not in allowed)):
                    raise workers.CliWorkerError('DOT_OUT_OF_SCOPE_CHANGES')
            registry = workers._LeaseRegistry(home)
            shared_lock = workers._admission_lock_base(home)
            with ct_storage.locked(shared_lock, stop_at=Path(shared_lock.anchor)), store.transaction() as connection:
                # Once the lease ends, a competing admission can remove the original registry entry.
                current = _owned_run(store, connection, run_id, owner)
                if (not dot_lease_remaining(current['metadata'])
                        and not registry.contains(owner[0], run_id, owner[2], store.path)):
                    raise workers.CliWorkerError('DOT_ACK_LEASE_SUPERSEDED')
                store.acknowledge(connection, run_id, payload['evidence'], observed, dot_changes=changes,
                                  guard_observed=guard_observed)
            registry.delete(owner[0], run_id, store.path)
        except workers.CliWorkerError as exc:
            raise workers.CliWorkerError(exc.reason, run_id=run_id,
                                         requires_ack=exc.reason != 'DOT_ACK_LEASE_SUPERSEDED') from None
        except workers._STATE_FAILURES:
            raise workers.CliWorkerError('STATE_UNAVAILABLE', run_id=run_id, requires_ack=True) from None
    return {'status': 'ACKNOWLEDGED', 'run_id': run_id, 'requires_ack': False,
            'baseline': baseline, 'observed': observed}


def execute(operation, payload, *, workspace, owner, store, lock_base, env, home, source_root):
    if operation == 'inspect':
        if payload not in (None, {}):
            raise workers.CliWorkerError('INVALID_PAYLOAD')
        executable = find_executable(workspace, env, home)
        with store.transaction(create=False) as connection:
            settings = store.dot_settings(connection, owner)
        if settings is not None:
            _check_settings(settings)
        return {'provider': 'dot', 'executable': str(executable), 'workspace': str(workspace),
                'requested_model': settings['model'] if settings else None,
                'requested_reasoning_effort': settings['reasoning_effort'] if settings else None,
                'availability_verified': False}
    if operation == 'ack':
        return _ack(payload, workspace, owner, store, home)
    if operation in ('run', 'reconcile'):
        return _run(payload, workspace=workspace, owner=owner, store=store, lock_base=lock_base,
                    env=env, home=home, source_root=source_root, reconcile=operation == 'reconcile')
    raise workers.CliWorkerError('INVALID_OPERATION')
