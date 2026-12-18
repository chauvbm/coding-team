"""Optional task ledger: structural/readiness checks, not authorization or orchestration."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import sys

try:
    from coding_team_policy import locked, atomic_write
except ImportError:  # also support importlib-based test consumers
    import importlib.util
    _spec = importlib.util.spec_from_file_location('ledger_policy_storage', Path(__file__).with_name('coding_team_policy.py'))
    _storage = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_storage)
    locked, atomic_write = _storage.locked, _storage.atomic_write

DEFAULTS = Path(__file__).resolve().parents[1] / 'references' / 'governance-defaults.json'
COUNTERS = ('revisions', 'repairs', 'diagnostics', 'recovery_total')
FINAL_ROLES = ('FinalQA', 'SelfCheck')
MATERIAL_SEVERITIES = ('BLOCKER', 'MAJOR')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def timestamp(value):
    require(nonempty(value), 'timestamp required')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    require(parsed.tzinfo is not None and parsed.utcoffset() is not None, 'timestamp requires timezone')
    return parsed


def fields(record, names, label):
    require(isinstance(record, dict), label + ' must be an object')
    require(all(nonempty(record.get(name)) for name in names), label + ' needs ' + ', '.join(names))


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'duplicate JSON key: ' + key)
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding='utf-8'), object_pairs_hook=unique)


def defaults():
    result = read_json(DEFAULTS)
    require(result.get('schema_version') == 1, 'unsupported governance defaults')
    return result


def counter(value):
    require(isinstance(value, dict) and set(value) == {'reserved', 'used'}, 'counter needs reserved and used')
    require(all(type(n) is int and n >= 0 for n in value.values()), 'counter must be nonnegative integers')
    require(value['used'] <= value['reserved'], 'used exceeds reserved counter')


def baseline_key(record):
    return tuple(record.get(k) for k in ('spec', 'plan', 'snapshot'))


def has_baseline_tuple(baseline):
    return isinstance(baseline, dict) and all(nonempty(value) for value in baseline_key(baseline))


def has_audit_baseline(baseline):
    # Structural provenance remains readable even if policy/recovery evidence is unusable.
    return (has_baseline_tuple(baseline) and isinstance(baseline.get('writers'), list)
            and all(nonempty(writer) for writer in baseline['writers']))


def historical_final_role(baseline):
    """Translate policy without depending on writer or recovery records."""
    policy = verification_policy(baseline)
    if policy == 'independent_final_qa':
        return 'FinalQA'
    if (policy == 'self_check' and baseline.get('gated', False) is False
            and baseline.get('required_reviews', []) == []):
        return 'SelfCheck'
    return None


def has_review_context(baseline):
    return has_audit_baseline(baseline) and historical_final_role(baseline) is not None


def current(record, baseline):
    return baseline_key(record) == baseline_key(baseline)


def verification_policy(baseline):
    # Missing policy is the original independent-QA contract, never an opt-out.
    return baseline.get('verification', 'independent_final_qa')


def distinct_core(baseline):
    return not baseline['gated'] or all(len({r['reviewer'] for r in baseline['required_reviews']
        if r['scope'] == scope and r['role'] in ('Architect', 'Developer', 'QA')}) == 3
        for scope in baseline['scopes'])


def portable_path(value):
    require(nonempty(value), 'owned path must be a relative file')
    normalized = value.replace('\\', '/')
    path = Path(normalized)
    win = PureWindowsPath(normalized)
    require(not path.is_absolute() and not win.is_absolute() and not win.drive and not win.root,
            'absolute owned path is forbidden')
    require('..' not in normalized.split('/'), 'parent traversal is forbidden')
    require(not any(c in normalized for c in '*?[]'), 'ownership requires explicit file paths')
    return path


def owned_path(root, value, *, inspect=True):
    relative = portable_path(value)
    path = root / relative
    resolved = path.resolve() if inspect else path
    require(resolved != root and resolved.is_relative_to(root), 'owned path escapes project root')
    require(not inspect or not resolved.is_dir(), 'owned path must name a file')
    return relative, resolved


def windows_location(path):
    """Native file identity plus the uncreated suffix, if any."""
    path = Path(os.path.abspath(path))  # Win32 pathname normalization.
    missing = []
    while True:
        try:
            metadata = path.stat()
        except FileNotFoundError:
            if path.parent == path:
                raise
            missing.append(path.name)
            path = path.parent
        else:
            identity = ((metadata.st_dev, metadata.st_ino) if metadata.st_ino
                        else str(path.resolve(strict=True)))
            return identity, path, tuple(reversed(missing))


def windows_future_alias(directory, left, right):
    """Compare names that do not yet have file IDs, honoring NTFS directory lookup."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    compare = kernel.CompareStringOrdinal
    compare.argtypes = (wintypes.LPCWSTR, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int, wintypes.BOOL)
    compare.restype = ctypes.c_int
    for a, b in zip(left, right):
        if a == b:
            continue
        result = compare(a, -1, b, -1, True)
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())
        if result != 2:  # CSTR_EQUAL
            return False

    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    info = kernel.GetFileInformationByHandleEx
    info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    info.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # FILE_READ_ATTRIBUTES, share read/write/delete, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS.
    handle = create(str(directory), 0x80, 7, None, 3, 0x02000000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        flags = wintypes.ULONG()
        if info(handle, 23, ctypes.byref(flags), ctypes.sizeof(flags)):  # FileCaseSensitiveInfo
            return not flags.value & 1  # FILE_CS_FLAG_CASE_SENSITIVE_DIR
        error = ctypes.get_last_error()
        if error in (1, 50, 87):  # File system or OS does not implement the information class.
            return True
        raise ctypes.WinError(error)
    finally:
        close(handle)


def delivery_declarations(state, ledger_path=None):
    """Validate the declared frontier without reading delivery bytes."""
    root = Path(state['project_root']).resolve()
    store_paths = (() if ledger_path is None else
                   (Path(ledger_path), Path(str(ledger_path) + '.lock')))
    if os.name == 'nt':
        stores = tuple(windows_location(path) for path in store_paths)

        def is_store(path, resolved):
            if not stores:
                return False
            identity, directory, missing = windows_location(path)
            return any(identity == store_id and len(missing) == len(store_missing)
                       and (missing == store_missing or windows_future_alias(directory, missing, store_missing))
                       for store_id, _, store_missing in stores)
    else:
        stores = tuple(path.resolve() for path in store_paths)

        def is_store(path, resolved):
            return resolved in stores

    declared = {}

    def declare(value):
        relative, path = owned_path(root, value, inspect=False)
        part = root
        for component in relative.parts:
            part /= component
            require(not part.is_symlink(), 'delivery file symlinks are unsupported: ' + value)
            try:
                metadata = part.lstat()
            except FileNotFoundError:
                break  # Missing declared files remain valid deletion states.
            require(not getattr(metadata, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                    'delivery file junctions/reparse points are unsupported: ' + value)
            if part == path:
                require(stat.S_ISREG(metadata.st_mode), 'delivery path must be a regular file: ' + value)
            else:
                require(stat.S_ISDIR(metadata.st_mode), 'delivery ancestor must be a directory: ' + value)
        _, resolved = owned_path(root, value)
        require(not is_store(path, resolved), 'ledger and lock cannot be delivered files')
        name = relative.as_posix()
        declared[name] = path
        return name
    for value in state.get('delivery_files', []):
        declare(value)
    work = []
    for item in state['work_items']:
        work.append({'id': item['id'], 'owner': item['owner'], 'required': item.get('required', True),
                     'files': sorted({declare(value) for value in item['files']})})
    return declared, work


def observe_delivery(state, ledger_path=None):
    """Return the binding and coverage count from one declared-file observation."""
    declared, work = delivery_declarations(state, ledger_path)
    files = []
    coverage_keys = set()
    for name, path in sorted(declared.items()):
        coverage_key = (name,)
        try:
            require(stat.S_ISREG(path.stat().st_mode), 'delivery path must be a regular file: ' + name)
            with path.open('rb') as stream:
                metadata = os.fstat(stream.fileno())
                mode = metadata.st_mode
                require(stat.S_ISREG(mode), 'delivery path must be a regular file: ' + name)
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                file_type = 'regular'
                executable_bits = mode & 0o111 if os.name == 'posix' else None
        except FileNotFoundError:
            digest = None  # An intentional deletion is also a content state.
            file_type, executable_bits = 'missing', None
        else:
            # Only coverage deduplicates Windows aliases; bindings keep every path.
            if os.name == 'nt':
                volume = getattr(metadata, 'st_dev', None)
                file_id = getattr(metadata, 'st_ino', 0)
                if volume is not None and file_id:
                    coverage_key = (volume, file_id)
        files.append({'path': name, 'sha256': digest, 'type': file_type,
                      'executable_bits': executable_bits})
        coverage_keys.add(coverage_key)
    return {'files': files, 'work': sorted(work, key=lambda item: item['id'])}, len(coverage_keys)


def freshness(state, ledger_path=None):
    """Observe only declared deliverables; no Git, repository or drive-wide scan."""
    return observe_delivery(state, ledger_path)[0]


def bind_new_reviews(state, start=0, ledger_path=None, *, allow_unbound_rejection=False):
    """Bind final or material-issue evidence without touching historical reviews."""
    baseline = state['baseline']
    material = {(issue['scope'], issue['id']) for issue in state['issues']
                if issue['severity'] in MATERIAL_SEVERITIES}
    binding = None
    binding_error = None
    for review in state['reviews'][start:]:
        require('freshness' not in review, 'review freshness is helper-managed')
        final_review = review['role'] in FINAL_ROLES and current(review, baseline)
        issue_approval = approved(review, baseline) and any((review['scope'], issue) in material
                                                           for issue in review['issues'])
        if not (final_review or issue_approval):
            continue
        if binding is None and binding_error is None:
            try:
                binding = freshness(state, ledger_path)
            except (OSError, ValueError) as error:
                binding_error = error
        # A plan approval can be recorded before its delivery content is readable.
        if binding_error is None:
            review['freshness'] = copy.deepcopy(binding)
        elif final_review and not (allow_unbound_rejection and direct_final_rejection(review, baseline)):
            raise binding_error


def validate(state, *, inspect_paths=True):
    require(isinstance(state, dict), 'ledger must be an object')
    require(type(state.get('schema_version')) is int and state['schema_version'] == 1, 'schema_version must be 1')
    fields(state, ('task_id', 'project_root', 'operating_state'), 'ledger')
    require(type(state.get('revision')) is int and state['revision'] >= 0, 'invalid revision')
    require(state['operating_state'] in ('ACTIVE', 'EVIDENCE_MODE', 'STOP_HOLD', 'PAUSED', 'PASS'), 'invalid operating_state')
    root = Path(state['project_root'])
    require(root.is_absolute() and root.is_dir(), 'project_root must be an existing absolute directory')
    root = root.resolve()
    require(isinstance(state.get('delivery_files', []), list), 'delivery_files must be a list')
    for filename in state.get('delivery_files', []):
        owned_path(root, filename, inspect=inspect_paths)
    b = state.get('baseline')
    fields(b, ('level', 'spec', 'plan', 'snapshot'), 'baseline')
    require(b['level'] in ('L0', 'L1', 'L2', 'L3'), 'invalid level')
    require(type(b.get('gated')) is bool, 'gated must be boolean')
    require(isinstance(b.get('scopes'), list) and b['scopes'] and all(nonempty(x) for x in b['scopes'])
            and len(set(b['scopes'])) == len(b['scopes']), 'invalid scopes')
    require(isinstance(b.get('acceptance'), list) and b['acceptance'] and all(nonempty(x) for x in b['acceptance']), 'acceptance required')
    require(isinstance(b.get('writers'), list) and all(nonempty(x) for x in b['writers']), 'writers required')
    require(isinstance(b.get('required_reviews'), list), 'required_reviews required')
    verification = verification_policy(b)
    require(verification in ('independent_final_qa', 'self_check'), 'invalid verification policy')
    require(verification != 'self_check' or not b['gated'] and not b['required_reviews'],
            'self_check requires ungated work without required review responsibilities')
    roles = set()
    for request in b['required_reviews']:
        fields(request, ('role', 'reviewer', 'scope'), 'required review')
        require(request['scope'] in b['scopes'], 'unknown review scope')
        key = (request['role'], request['scope'])
        require(key not in roles, 'duplicate review responsibility')
        roles.add(key)
    if b['gated']:
        for scope in b['scopes']:
            require(all((role, scope) in roles for role in ('Architect', 'Developer', 'QA')), 'gated scope requires three core roles')
    counts = state.get('counters')
    require(isinstance(counts, dict) and set(counts) == set(COUNTERS) | {'defects', 'recoveries'}, 'invalid counters')
    for key in COUNTERS:
        counter(counts[key])
    for group in ('defects', 'recoveries'):
        require(isinstance(counts[group], dict), 'invalid counter group')
        for key, value in counts[group].items():
            require(nonempty(key), 'invalid counter ID')
            counter(value)
    require(sum(v['reserved'] for v in counts['recoveries'].values()) <= counts['recovery_total']['reserved'], 'recovery total below reservations')
    require(sum(v['used'] for v in counts['recoveries'].values()) <= counts['recovery_total']['used'], 'recovery total below used attempts')
    for key in ('issues', 'reviews', 'transfers', 'work_items', 'audit'):
        require(isinstance(state.get(key), list), key + ' must be a list')
        ids = [row.get('id') for row in state[key] if isinstance(row, dict)]
        require(len(ids) == len(state[key]) and all(nonempty(i) for i in ids) and len(ids) == len(set(ids)), key + ' needs unique IDs')
    for issue in state['issues']:
        fields(issue, ('id', 'scope', 'severity', 'status', 'closure_criteria'), 'issue')
        require(issue['scope'] in b['scopes'], 'unknown issue scope')
        require(issue['severity'] in ('BLOCKER', 'MAJOR', 'MINOR', 'SUGGESTION'), 'invalid severity')
        require(issue['status'] in ('OPEN', 'CONTESTED', 'RESOLVED'), 'invalid issue status')
        require(isinstance(issue.get('originators'), list) and issue['originators'], 'issue originators required')
        for origin in issue['originators']:
            fields(origin, ('reviewer', 'statement'), 'originator')
        require(isinstance(issue.get('aliases'), list) and all(nonempty(x) for x in issue['aliases']), 'aliases required')
    for review in state['reviews']:
        fields(review, ('id', 'reviewer', 'role', 'scope', 'spec', 'plan', 'snapshot', 'evidence'), 'review')
        require(review['scope'] in b['scopes'], 'unknown review scope')
        require(review.get('verdict') in ('APPROVED', 'REJECTED'), 'invalid verdict')
        require(type(review.get('directly_verified')) is bool, 'directly_verified must be boolean')
        require(isinstance(review.get('issues'), list) and all(nonempty(i) for i in review['issues']), 'review issues required')
        require(set(review['issues']) <= {i['id'] for i in state['issues']}, 'review references unknown issue')
        if 'verified_at' in review:
            timestamp(review['verified_at'])
        if 'freshness' in review:
            require(isinstance(review['freshness'], dict), 'review freshness must be an object')
    rejection_ids = {r['id'] for r in state['reviews'] if r['role'] in FINAL_ROLES and r['verdict'] == 'REJECTED'}
    deadlines = state.get('review_deadlines', {})
    require(isinstance(deadlines, dict), 'review_deadlines must be an object')
    for key, deadline in deadlines.items():
        require(nonempty(key), 'deadline key required')
        fields(deadline, ('reviewer', 'role', 'scope', 'at'), 'original review deadline')
        require(deadline['scope'] in b['scopes'], 'unknown deadline scope')
        timestamp(deadline['at'])
    for transfer in state['transfers']:
        fields(transfer, ('id', 'role', 'scope', 'from', 'to', 'reason', 'spec', 'plan', 'snapshot', 'recovery_key'), 'transfer')
        require(transfer['scope'] in b['scopes'] and transfer['from'] != transfer['to'], 'invalid transfer')
        require(transfer.get('unavailable') is True, 'transfer requires unavailable predecessor')
        require(type(transfer.get('attempt')) is int and transfer['attempt'] > 0, 'transfer attempt required')
    attempts = [(t['recovery_key'], t['attempt']) for t in state['transfers']]
    require(len(attempts) == len(set(attempts)), 'a recovery attempt cannot appoint multiple replacements')
    for transfer in state['transfers']:
        require(not any(previous['to'] == transfer['from'] and previous['role'] == transfer['role']
                        and previous['scope'] == transfer['scope'] for previous in state['transfers']),
                'chained reviewer replacement is unsupported; retain original responsibility and deadline')
    owners = {}
    for work in state['work_items']:
        fields(work, ('id', 'owner', 'status'), 'work item')
        require(work['status'] in ('PENDING', 'ACTIVE', 'DONE', 'CANCELLED'), 'invalid work status')
        require(isinstance(work.get('files'), list), 'files required')
        require(type(work.get('required', True)) is bool, 'required work flag must be boolean')
        if 'cancellation' in work:
            fields(work['cancellation'], ('reason', 'authority', 'spec', 'plan', 'snapshot'), 'work cancellation')
            require(type(work['cancellation'].get('acceptance_unchanged')) is bool,
                    'cancellation must state whether acceptance is unchanged')
        for filename in work['files']:
            _, resolved = owned_path(root, filename, inspect=inspect_paths)
            if work['status'] == 'ACTIVE':
                key = str(resolved).casefold()  # conservative collision handling across hosts
                require(key not in owners, 'duplicate active file ownership: ' + filename)
                owners[key] = work['owner']
        require(work['owner'] in b['writers'] or not work['files'], 'file owner missing from writers')
    require(state.get('continuation') is None or isinstance(state['continuation'], dict), 'invalid continuation')
    if state.get('continuation'):
        fields(state['continuation'], ('source', 'scope'), 'continuation claim')
        require(type(state['continuation'].get('repair_extension')) is bool, 'repair_extension must be boolean')
    for index, event in enumerate(state['audit']):
        fields(event, ('id', 'at', 'reason', 'action'), 'audit event')
        require(event.get('revision') == index, 'audit revision sequence invalid')
        carried = event.get('final_dissent_carried', [])
        require(isinstance(carried, list) and all(nonempty(item_id) and item_id in rejection_ids for item_id in carried)
                and len(set(carried)) == len(carried), 'invalid audit final dissent checkpoint')
        if 'final_dissent_carried' in event:
            require(has_audit_baseline(event.get('baseline')), 'invalid audit final dissent baseline')
    require(len(state['audit']) == state['revision'] + 1, 'audit length does not match revision')
    for collection in ('reviews', 'transfers'):
        positions = {row['id']: index for index, row in enumerate(state[collection])}
        last = -1
        for event in state['audit']:
            appends = event.get(collection + '_appended', [])
            require(isinstance(appends, list), 'invalid audit append provenance')
            for item_id in appends:
                require(nonempty(item_id) and positions.get(item_id, -1) > last
                        and has_audit_baseline(event.get('baseline')),
                        'invalid audit append provenance')
                last = positions[item_id]
    originator_role_repairs(state)
    return state


def validate_new_originator_roles(state, previous=None):
    """Tolerate a persisted malformed role, but never author another one."""
    known = {i['id']: len(i['originators']) for i in previous['issues']} if previous is not None else {}
    for issue in state['issues']:
        for origin in issue['originators'][known.get(issue['id'], 0):]:
            require('role' not in origin or nonempty(origin['role']), 'originator role must be a nonempty string')


def originator_role_repairs(state):
    """Return audited role corrections without changing original attribution."""
    issues = {issue['id']: issue for issue in state['issues']}
    repairs = {}
    for event in state['audit']:
        if event['action'] != 'repair-originator-role' and 'originator_role_repair' not in event:
            continue
        payload = event.get('originator_role_repair')
        origin = role_repair_target(issues, payload)
        key = payload['id'], payload['originator_index']
        require(event['action'] == 'repair-originator-role' and key not in repairs
                and not nonempty(origin.get('role')), 'invalid or duplicate audit originator role repair')
        repairs[key] = payload['role']
    return repairs


def role_repair_target(issues, payload):
    fields(payload, ('id', 'role', 'evidence'), 'originator role repair')
    require(set(payload) == {'id', 'originator_index', 'role', 'evidence'},
            'originator role repair requires an exact issue and originator index')
    index = payload['originator_index']
    issue = issues.get(payload['id'])
    require(issue is not None and type(index) is int and 0 <= index < len(issue['originators']),
            'unknown issue or originator index for role repair')
    return issue['originators'][index]


def direct_final_rejection(review, baseline):
    return (review['role'] in FINAL_ROLES and current(review, baseline)
            and review['verdict'] == 'REJECTED' and review['directly_verified'])


def same_json(left, right):
    """Compare JSON data without conflating booleans with numbers."""
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def validate_review_write(state, ledger_path, previous=None):
    """Preflight declarations unless only direct current rejections are appended."""
    validate(state, inspect_paths=False)
    rejection_only = False
    if previous is not None:
        start = len(previous['reviews'])
        appended = state['reviews'][start:]
        rejection_only = (bool(appended)
                          and all(direct_final_rejection(r, state['baseline']) for r in appended)
                          and same_json({**state, 'reviews': state['reviews'][:start]}, previous))
    if not rejection_only:
        delivery_declarations(state, ledger_path)
        validate(state)
    return rejection_only


def approved(review, baseline):
    return current(review, baseline) and review['verdict'] == 'APPROVED' and review['directly_verified']


def append_events(state, collection):
    return {item_id: entry for entry in state['audit']
            for item_id in entry.get(collection + '_appended', [])}


def applicable_at_recording(record, events, later_baselines):
    entry = events.get(record['id'])
    if entry is not None:
        return current(record, entry['baseline'])
    return baseline_key(record) not in later_baselines


def reopening_revisions(state):
    previous, reopened = {}, {}
    for entry in state['audit']:
        for issue in entry.get('issue_states') or ():
            issue_id, status = issue['id'], issue['status']
            if previous.get(issue_id) == 'RESOLVED' and status in ('OPEN', 'CONTESTED'):
                reopened[issue_id] = entry['revision']
            previous[issue_id] = status
    return reopened


def within_recovery_limits(counters, limits):
    return (counters.get('recovery_total', {}).get('reserved', 0) <= limits['recovery_total']
            and all(v['reserved'] <= limits['recovery_per_role_or_operation']
                    for v in counters.get('recoveries', {}).values()))


def transfer_terms_apply(transfer, baseline, counters, deadlines, limits):
    key = transfer['recovery_key']
    deadline = deadlines.get(key, {})
    used = counters.get('recoveries', {}).get(key, {}).get('used', 0)
    return ('writers' in baseline and transfer['to'] not in baseline['writers']
            and transfer['attempt'] <= min(used, limits['recovery_per_role_or_operation'])
            and (deadline.get('reviewer'), deadline.get('role'), deadline.get('scope')) ==
                (transfer['from'], transfer['role'], transfer['scope']))


def authorized_transfer(transfer, baseline, counters, deadlines, limits):
    return current(transfer, baseline) and transfer_terms_apply(transfer, baseline, counters, deadlines, limits)


def audited_review_context(event):
    """Malformed historical context cannot authorize a transfer or settle dissent."""
    if not has_review_context(event.get('baseline')):
        return None
    counters, deadlines = event.get('counters'), event.get('review_deadlines')
    try:
        require(isinstance(counters, dict) and isinstance(deadlines, dict), 'invalid recovery context')
        recoveries = counters.get('recoveries')
        require(isinstance(recoveries, dict), 'invalid recovery context')
        for key, value in recoveries.items():
            require(nonempty(key), 'invalid recovery counter ID')
            counter(value)
        total = counters.get('recovery_total')
        counter(total)
        require(all(sum(value[field] for value in recoveries.values()) <= total[field]
                    for field in ('reserved', 'used')), 'inconsistent recovery totals')
        for key, deadline in deadlines.items():
            require(nonempty(key), 'invalid deadline key')
            fields(deadline, ('reviewer', 'role', 'scope', 'at'), 'original review deadline')
            timestamp(deadline['at'])
    except (ValueError, OverflowError):
        return None
    return counters, deadlines


def final_duty(record, person):
    return record[person], record['role'], record['scope']


def audited_final_transfers(state, authority, checkpoints):
    """Prove a bounded handoff followed an outstanding final duty, not a baseline."""
    duties = {r['id']: final_duty(r, 'reviewer') for r in state['reviews']
              if r['role'] in FINAL_ROLES and r['verdict'] == 'REJECTED'}
    audit = state['audit']
    inherited = []
    for transfer in state['transfers']:
        if transfer['role'] not in FINAL_ROLES or current(transfer, authority.baseline):
            continue
        handoff = authority.transfer_events.get(transfer['id'])
        if handoff is None or not authority.usable_transfer_recording(transfer):
            continue  # No usable proof of the appointment at its own tuple.
        prior = handoff
        crossed = False
        duty = final_duty(transfer, 'from')
        for entry in audit[handoff['revision'] + 1:]:
            next_baseline = entry.get('baseline')
            if audited_review_context(entry) is None:
                break
            if not current(prior['baseline'], next_baseline):
                if not any(duties[item_id] == duty for item_id in checkpoints.get(entry['revision'], ())):
                    break  # No demonstrated carry, or the obligation was already resolved.
                # The outgoing revision must already prove the used attempt and
                # original deadline; the incoming revision cannot authorize it.
                if not crossed and not authority.unique_outgoing_appointment(transfer, state['transfers'], prior):
                    break
                crossed = True
            prior = entry
        else:
            # Require the current audited revision to retain the appointment's
            # terms. An unaudited writer edit cannot reassign the duty.
            if (crossed and current(prior['baseline'], authority.baseline)
                    and authority.has_transfer_terms(transfer, prior)):
                inherited.append(transfer)
    return inherited


class ReviewAuthority:
    def __init__(self, baseline, transfers, counters, deadlines, limits, review_events, transfer_events,
                 later_baselines):
        self.baseline, self.deadlines, self.limits = baseline, deadlines, limits
        self.counters = counters
        self.review_events, self.transfer_events = review_events, transfer_events
        self.later_baselines = later_baselines
        self.recovery_ok = within_recovery_limits(counters, limits)
        self.transfers = [t for t in transfers if self.recovery_ok
                          and authorized_transfer(t, baseline, counters, deadlines, limits)
                          and self.usable_transfer_recording(t)]

    def applicable_review(self, review):
        return applicable_at_recording(review, self.review_events, self.later_baselines)

    def usable_transfer_recording(self, transfer):
        event = self.transfer_events.get(transfer['id'])
        return (applicable_at_recording(transfer, self.transfer_events, self.later_baselines)
                and (event is None or audited_review_context(event) is not None))

    def has_transfer_terms(self, transfer, event):
        context = audited_review_context(event)
        if context is None:
            return False
        counters, deadlines = context
        return (within_recovery_limits(counters, self.limits)
                and same_json(deadlines.get(transfer['recovery_key']), self.deadlines.get(transfer['recovery_key']))
                and transfer_terms_apply(transfer, event['baseline'], counters, deadlines, self.limits))

    def has_current_transfer_terms(self, transfer):
        return self.recovery_ok and transfer_terms_apply(
            transfer, self.baseline, self.counters, self.deadlines, self.limits)

    def unique_outgoing_appointment(self, appointment, transfers, outgoing):
        duty = final_duty(appointment, 'from')
        applicable = []
        for candidate in transfers:
            if final_duty(candidate, 'from') != duty or not current(candidate, outgoing['baseline']):
                continue
            recorded = self.transfer_events.get(candidate['id'])
            if recorded is not None and recorded['revision'] > outgoing['revision']:
                continue
            # An uncertain competing appointment cannot confer authority, but
            # may still prevent proving the outgoing appointment was unique.
            if (applicable_at_recording(candidate, self.transfer_events, self.later_baselines)
                    and self.has_transfer_terms(candidate, outgoing)):
                applicable.append(candidate)
        return applicable == [appointment]

    def review_terms_apply(self, review, *, carried_transfer=None):
        if review['role'] in ('QA', 'FinalQA') and review['reviewer'] in self.baseline['writers']:
            return False
        inherited = [t for t in self.transfers if final_duty(t, 'to') == final_duty(review, 'reviewer')]
        if carried_transfer is not None:
            if not self.has_current_transfer_terms(carried_transfer):
                return False
            inherited.append(carried_transfer)
        recorded = self.review_events.get(review['id'])
        if recorded is not None and audited_review_context(recorded) is None:
            return False
        for transfer in inherited:
            handoff = self.transfer_events.get(transfer['id'])
            # A managed append is necessarily after a legacy transfer. Legacy
            # reviews cannot prove order relative to even a legacy transfer.
            if recorded is None or (handoff is not None and recorded['revision'] < handoff['revision']):
                return False
            if (not current(review, recorded['baseline'])
                    or (transfer is not carried_transfer and not current(transfer, recorded['baseline']))
                    or not self.has_transfer_terms(transfer, recorded)):
                return False  # Later recovery/deadline entries cannot authorize earlier review evidence.
            if ('verified_at' not in review or timestamp(review['verified_at']) >
                    timestamp(self.deadlines[transfer['recovery_key']]['at'])):
                return False
        return True

    def accepted(self, review, *, carried_transfer=None):
        return approved(review, self.baseline) and self.review_terms_apply(review, carried_transfer=carried_transfer)

    def responsible(self, person, role, scope):
        matches = [t for t in self.transfers if (t['from'], t['role'], t['scope']) == (person, role, scope)]
        if not matches:
            return person
        # Validation disallows chains; ambiguity still cannot satisfy a duty.
        return matches[0]['to'] if len(matches) == 1 else None


def final_role(baseline):
    return 'SelfCheck' if verification_policy(baseline) == 'self_check' else 'FinalQA'


def outstanding_final_dissent(reviews, pending, authority, is_bound, carried_transfers=()):
    latest = {}
    pending = pending.copy()
    for index, review in reviews:
        key = (review['reviewer'], review['role'], review['scope'])
        latest[key] = (index, review)
        if review['role'] == final_role(authority.baseline) and review['verdict'] == 'REJECTED':
            pending[key] = max(index, pending.get(key, -1))
    for duty, rejected_at in list(pending.items()):
        reviewer, role, scope = duty
        carried = [t for t in carried_transfers if final_duty(t, 'from') == duty]
        applicable = [t for t in authority.transfers if final_duty(t, 'from') == duty] + carried
        if len(applicable) > 1:
            continue  # Never pick a winner from ambiguous appointments.
        person = applicable[0]['to'] if applicable else reviewer
        confirmation = latest.get((person, role, scope))
        if (confirmation and confirmation[0] > rejected_at
                and authority.accepted(confirmation[1], carried_transfer=carried[0] if carried else None)
                and is_bound(confirmation[1])):
            del pending[duty]
    return pending


def audited_final_history(state):
    """Resolve an exact tuple's role only if its prior policy records agree."""
    rejections = {r['id']: r for r in state['reviews']
                  if r['role'] in FINAL_ROLES and r['verdict'] == 'REJECTED'}
    roles, checkpoints = {}, {}
    for entry in state['audit']:
        if 'final_dissent_carried' in entry:
            # A checkpoint is derived evidence, not a new source of duties.
            # Check the rejection's outgoing tuple, not the incoming policy.
            checkpoints[entry['revision']] = [item_id for item_id in entry['final_dissent_carried']
                if roles.get(baseline_key(rejections[item_id])) in (None, rejections[item_id]['role'])]
        baseline = entry.get('baseline')
        if has_baseline_tuple(baseline):
            key = baseline_key(baseline)
            role = historical_final_role(baseline)
            if roles.setdefault(key, role) != role:
                roles[key] = None
    return roles, checkpoints


def legacy_final_dissent(state, limits, authority, by_baseline, known_roles, audit, *, unobserved=None):
    # Old rollovers lack live content observations; replay known baselines
    # with the evidence that was recorded, without modifying the legacy log.
    past = {}
    current_key = baseline_key(authority.baseline)
    missing_tuple = False
    for entry in audit:
        baseline = entry.get('baseline')
        if not has_baseline_tuple(baseline):
            missing_tuple = True
            continue
        key = baseline_key(baseline)
        context = audited_review_context(entry)
        if context is not None and key != current_key and known_roles[key] is not None:
            past[key] = (baseline, *context)
    pending = {}
    for key, reviews in by_baseline.items():
        # Only a missing tuple can make a rejection for an unseen tuple plausible.
        if key == current_key or (key not in known_roles and not missing_tuple):
            continue
        role = known_roles.get(key)
        for index, review in reviews:
            if review['verdict'] != 'REJECTED' or role not in (None, review['role']):
                continue
            recorded = authority.review_events.get(review['id'])
            if key not in past or (recorded is not None and audited_review_context(recorded) is None):
                # Tuple applicability was checked before grouping; a matching
                # append can prove it was not stale without proving it was settled.
                duty = (review['reviewer'], review['role'], review['scope'])
                pending[duty] = max(index, pending.get(duty, -1))
    for key, (baseline, counters, deadlines) in past.items():
        historical = ReviewAuthority(baseline, state['transfers'], counters, deadlines, limits,
                                     authority.review_events, authority.transfer_events, authority.later_baselines)
        pending = outstanding_final_dissent(by_baseline.get(key, ()), pending, historical,
                                            lambda review: key != unobserved and 'freshness' in review)
    return pending


def displaced_final_dissent(state, limits, authority, by_baseline, checkpoints, carried_ids):
    # A legacy checkpoint kept only the latest rejection per duty. A wrong-role
    # record could have replaced an earlier genuine rejection for the same duty.
    first, latest = next(iter(checkpoints)), next(reversed(checkpoints))
    audit = state['audit']
    dropped = set(audit[first]['final_dissent_carried']).intersection(audit[latest]['final_dissent_carried'])
    dropped.difference_update(carried_ids)
    if not dropped:
        return {}
    cutoffs = {final_duty(r, 'reviewer'): index for index, r in enumerate(state['reviews']) if r['id'] in dropped}
    relevant = {}
    for key, reviews in by_baseline.items():
        for index, review in reviews:
            cutoff = cutoffs.get(final_duty(review, 'reviewer'))
            recorded = authority.review_events.get(review['id'])
            if cutoff is not None and (recorded is None or recorded['revision'] < first):
                if index < cutoff or (review['verdict'] == 'APPROVED' and recorded is not None):
                    relevant.setdefault(key, []).append((index, review))
    if not relevant:
        return {}
    prefix = audit[:first]
    prior_roles, _ = audited_final_history({**state, 'audit': prefix})
    outgoing = prefix[-1].get('baseline') if prefix else None
    # Do not claim to know the outgoing file observation of an old rollover.
    unobserved = baseline_key(outgoing) if has_baseline_tuple(outgoing) else None
    return legacy_final_dissent(state, limits, authority, relevant, prior_roles, prefix, unobserved=unobserved)


def review_authority(state, limits, *, incoming=None):
    # An unmanaged record cannot be evidence for a baseline introduced by a
    # later, managed rollover. Retain legacy records for earlier known tuples.
    later_baselines = {baseline_key(entry['baseline']) for entry in state['audit']
                       if 'final_dissent_carried' in entry}
    if incoming is not None:
        later_baselines.add(baseline_key(incoming))
    return ReviewAuthority(state['baseline'], state['transfers'], state['counters'],
                           state.get('review_deadlines', {}), limits,
                           append_events(state, 'reviews'), append_events(state, 'transfers'), later_baselines)


def final_dissent(state, limits, authority, is_fresh):
    by_baseline = {}
    for index, review in enumerate(state['reviews']):
        if review['role'] in FINAL_ROLES and authority.applicable_review(review):
            by_baseline.setdefault(baseline_key(review), []).append((index, review))
    known_roles, checkpoints = audited_final_history(state)
    checkpoint = next(reversed(checkpoints.values()), None)
    if checkpoint is None:
        pending = legacy_final_dissent(state, limits, authority, by_baseline, known_roles, state['audit'])
    else:
        carried_ids = set(checkpoint)
        pending = displaced_final_dissent(state, limits, authority, by_baseline, checkpoints, carried_ids)
        pending.update({final_duty(r, 'reviewer'): index for index, r in enumerate(state['reviews'])
                        if r['id'] in carried_ids})
    current_reviews = by_baseline.get(baseline_key(authority.baseline), ())
    return outstanding_final_dissent(current_reviews, pending, authority, is_fresh,
                                     audited_final_transfers(state, authority, checkpoints))


def fresh_binding(review, observed):
    return observed is not None and review.get('freshness') == observed


def applicable_issue_reviews(issue, authority, reviews, reopened):
    issue_id = issue['id']
    reopened_at = reopened.get(issue_id)
    issue_reviews = [r for r in reviews if r['scope'] == issue['scope'] and issue_id in r['issues']]
    eligible = [r for r in issue_reviews if reopened_at is None or
                (r['id'] in authority.review_events and authority.review_events[r['id']]['revision'] > reopened_at)]
    return issue_reviews, eligible


def inferred_originator_roles(reviewer, scope, eligible, authority):
    return {r['role'] for r in eligible if authority.review_terms_apply(r)
            and r['reviewer'] in (reviewer, authority.responsible(reviewer, r['role'], scope))}


def readiness(state, ledger_path=None):
    # Changed filesystem state is a readiness HOLD, not a malformed historical record.
    validate(state, inspect_paths=False)
    d, b, c = defaults(), state['baseline'], state['counters']
    blockers = []
    def block(condition, message):
        if condition:
            blockers.append(message)
    continuation = state.get('continuation') or {}
    extension = continuation.get('repair_extension') is True and continuation.get('scope') == state['task_id']
    block(c['revisions']['reserved'] > d['revision_cycles'][b['level']] and not extension, 'revision allowance exceeded without continuation claim')
    block((c['repairs']['reserved'] > d['repair_batches'] or any(v['reserved'] > d['repair_attempts_per_defect'] for v in c['defects'].values())) and not extension, 'repair allowance exceeded without continuation claim')
    block(c['diagnostics']['reserved'] > d['diagnostic_dispatches'], 'diagnostic allowance exceeded')
    authority = review_authority(state, d)
    block(not authority.recovery_ok, 'recovery allowance exceeded')
    block(state['operating_state'] in ('STOP_HOLD', 'PAUSED'), 'operating state is ' + state['operating_state'])
    reviews = [r for r in state['reviews'] if current(r, b) and authority.applicable_review(r)]
    if b['gated']:
        for scope in b['scopes']:
            representatives = [authority.responsible(r['reviewer'], r['role'], scope) for r in b['required_reviews']
                               if r['scope'] == scope and r['role'] in ('Architect', 'Developer', 'QA')]
            block(None in representatives or len(set(representatives)) != 3,
                  'effective gated core representatives are not independent: ' + scope)
    for request in b['required_reviews']:
        person = authority.responsible(request['reviewer'], request['role'], request['scope'])
        verdicts = [r for r in reviews if (r['reviewer'], r['role'], r['scope']) ==
                    (person, request['role'], request['scope'])]
        block(not verdicts or not authority.accepted(verdicts[-1]),
              'missing current applicable approval: ' + request['role'] + '/' + request['scope'])
    material_evidence = {}
    reopened = reopening_revisions(state)
    repairs = originator_role_repairs(state)
    for issue in state['issues']:
        issue_id, scope = issue['id'], issue['scope']
        issue_reviews, eligible = applicable_issue_reviews(issue, authority, reviews, reopened)
        obligations = set()
        unresolved_roles = False
        for index, origin in enumerate(issue['originators']):
            role = repairs.get((issue_id, index), origin.get('role'))
            if not nonempty(role):
                if 'role' in origin:
                    block(True, 'malformed originator role; repair-originator-role for issue: ' + issue_id)
                    unresolved_roles = True
                    continue
                possible = inferred_originator_roles(origin['reviewer'], scope, eligible, authority)
                if len(possible) != 1:
                    unresolved_roles = True
                    continue
                role = next(iter(possible))
            obligations.add((origin['reviewer'], role))
        if issue['severity'] not in MATERIAL_SEVERITIES:
            continue
        closure = next((r for r in eligible if r['id'] == issue.get('closed_by')), None)
        accepted = (not unresolved_roles and issue['status'] == 'RESOLVED' and closure is not None
                    and closure['role'] in ('QA', 'FinalQA') and authority.accepted(closure))
        if accepted:
            obligations.add((closure['reviewer'], closure['role']))
            obligations.update((r['reviewer'], r['role']) for r in issue_reviews if r['verdict'] == 'REJECTED')
            evidence = []
            for reviewer, role in obligations:
                person = authority.responsible(reviewer, role, scope)
                confirmations = [r for r in eligible if (r['reviewer'], r['role']) == (person, role)]
                if not confirmations or not authority.accepted(confirmations[-1]):
                    accepted = False
                    break
                evidence.append(confirmations[-1])
            if accepted:
                # closed_by anchors the resolution; fresh evidence can come from
                # a new matching review by the effective closer or successor.
                material_evidence[issue_id] = evidence
        block(not accepted, 'unresolved material issue: ' + issue_id)
    gate_blockers = list(blockers)
    try:
        observed, declared_count = observe_delivery(state, ledger_path)
    except (OSError, ValueError) as error:
        observed = None
        block(True, 'cannot verify delivered file freshness: ' + str(error))
    def fresh_review(review):
        return fresh_binding(review, observed)
    for issue_id, evidence in material_evidence.items():
        block(not all(fresh_review(r) for r in evidence),
              'missing or stale material issue content binding; record-review for issue: ' + issue_id)
    for work in state['work_items']:
        if not work.get('required', True):
            continue
        cancellation = work.get('cancellation') or {}
        cancelled = (work['status'] == 'CANCELLED' and bool(cancellation)
                     and current(cancellation, b))
        block(work['status'] != 'DONE' and not cancelled, 'unfinished required work: ' + work['id'])
    role = final_role(b)
    for scope in b['scopes']:
        verdicts = [r for r in reviews if r['role'] == role and r['scope'] == scope]
        label = 'current direct self-check' if role == 'SelfCheck' else 'independent final QA'
        block(not verdicts or not authority.accepted(verdicts[-1]), 'missing ' + label + ': ' + scope)
        block(bool(verdicts) and not fresh_review(verdicts[-1]),
              'missing or stale final content binding; record-review after verifying declared files: ' + scope)
    for predecessor, _, scope in final_dissent(state, d, authority, fresh_review):
        block(True, 'unresolved final verification rejection: ' + predecessor + '/' + scope)
    if observed is None:
        declared_count = len({portable_path(value).as_posix() for value in state.get('delivery_files', [])
                              + [value for item in state['work_items'] for value in item['files']]})
    coverage = {'scope': 'declared_files_only', 'declared_file_count': declared_count,
                'status': 'UNAVAILABLE' if observed is None else 'EMPTY' if not declared_count else 'OBSERVED',
                'posix_executable_bits': os.name == 'posix',
                'notice': ('No declared file coverage; PASS does not verify project files.' if not declared_count
                           else 'Only declared files are covered; omitted files are not verified.')}
    return {'valid': True, 'revision': state['revision'], 'gate': 'HOLD' if gate_blockers else 'PASS',
            'delivery': 'HOLD' if blockers else 'PASS', 'gate_blockers': gate_blockers, 'blockers': blockers,
            'verification': verification_policy(b),
            'file_coverage': coverage,
            'authority_claims_verified': False}


def monotonic(old, new):
    for key, value in old.items():
        require(key in new, 'counter history cannot be deleted')
        if isinstance(value, dict):
            monotonic(value, new[key])
        else:
            require(new[key] >= value, 'cumulative counters cannot decrease')


def acceptance_criteria(baseline):
    # Ordering, duplicates and whitespace do not substantively revise acceptance.
    criteria = baseline.get('acceptance') if isinstance(baseline, dict) else None
    if not isinstance(criteria, list) or not criteria or not all(nonempty(x) for x in criteria):
        return None
    return {' '.join(criterion.split()) for criterion in criteria}


def cancellation_decision(work):
    if work is None or work.get('status') != 'CANCELLED':
        return None
    cancellation = work.get('cancellation')
    if not isinstance(cancellation, dict) or cancellation.get('acceptance_unchanged') is not False:
        return None
    return {**work, 'cancellation': {k: v for k, v in cancellation.items()
                                     if k not in ('spec', 'plan', 'snapshot')}}


def audited_cancellation(previous, work, criteria):
    """Prove the original decision within an unbroken, unchanged work history."""
    def audited_work(event):
        rows = event.get('work_states')
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            return False, None
        matches = [row for row in rows if row.get('id') == work['id']]
        return len(matches) <= 1, matches[0] if matches else None

    audit = previous['audit']
    if not same_json(audited_work(audit[-1]), (True, work)):
        return False
    decision = cancellation_decision(work)
    original = None
    for event in reversed(audit):
        known, recorded = audited_work(event)
        if not known:
            return False
        baseline = event.get('baseline')
        if not same_json(cancellation_decision(recorded), decision):
            return (original is not None and has_baseline_tuple(baseline)
                    and original['action'] == 'update'
                    and current(original['work']['cancellation'], original['baseline'])
                    and not current(original['baseline'], baseline)
                    and acceptance_criteria(baseline) not in (None, criteria))
        if not has_baseline_tuple(baseline) or acceptance_criteria(baseline) != criteria:
            return False
        # If the binding changed, that transaction must have bound it to its
        # own tuple. Unchanged entries may be stale after a rollover.
        if original is not None and not same_json(original['work']['cancellation'], recorded['cancellation']):
            if original['action'] != 'update' or not current(original['work']['cancellation'],
                                                            original['baseline']):
                return False
        original = {'baseline': baseline, 'work': recorded, 'action': event['action']}
    return False


def validate_new_cancellations(state, previous=None):
    baseline = state['baseline']
    previous_work = {work['id']: work for work in previous['work_items']} if previous is not None else {}
    for work in state['work_items']:
        prior = previous_work.get(work['id'])
        if work['status'] != 'CANCELLED' or work == prior:
            continue
        cancellation = work.get('cancellation') or {}
        require(bool(cancellation) and current(cancellation, baseline),
                'cancelling work requires current cancellation evidence and authority claim')
        decision = cancellation_decision(prior)
        if decision is not None:
            require(not cancellation['acceptance_unchanged'],
                    're-attestation cannot change the original acceptance-changing cancellation decision')
            if same_json(cancellation_decision(work), decision):
                criteria = acceptance_criteria(baseline)
                require(acceptance_criteria(previous['baseline']) == criteria
                        and audited_cancellation(previous, prior, criteria),
                        'cancellation re-attestation requires unchanged acceptance criteria and a valid audited decision')
                continue
        if not cancellation['acceptance_unchanged']:
            require(previous is not None and not current(previous['baseline'], baseline)
                    and acceptance_criteria(previous['baseline']) != acceptance_criteria(baseline),
                    'changed cancellation acceptance requires a fresh baseline and revised acceptance criteria')


def transition(old, new, *, repair_responsibilities=False, resuming=False):
    for key in ('task_id', 'project_root', 'schema_version', 'revision'):
        require(new.get(key) == old[key], key + ' is helper-managed or immutable')
    require(same_json(new['audit'], old['audit']), 'audit is helper-managed or immutable')
    require(resuming or old['operating_state'] not in ('STOP_HOLD', 'PAUSED')
            or new['operating_state'] == old['operating_state'],
            'stopped state requires dedicated resume with changed condition and authority claim')
    require(old['baseline']['level'] == new['baseline']['level'], 'task level cannot reset allowances')
    require(set(old['baseline']['writers']) <= set(new['baseline']['writers']), 'writer attribution cannot be removed')
    require(set(old['baseline']['scopes']) <= set(new['baseline']['scopes']), 'scope history cannot be removed')
    require(not old['baseline']['gated'] or new['baseline']['gated'], 'required gate cannot be removed')
    require(verification_policy(old['baseline']) != 'independent_final_qa'
            or verification_policy(new['baseline']) == 'independent_final_qa',
            'independent verification policy cannot be downgraded')
    if repair_responsibilities:
        require(not distinct_core(old['baseline']) and distinct_core(new['baseline']),
                'responsibility repair only corrects legacy duplicate core identities')
        require({(r['role'], r['scope']) for r in old['baseline']['required_reviews']} ==
                {(r['role'], r['scope']) for r in new['baseline']['required_reviews']},
                'responsibility repair must retain every role and scope')
        for previous in old['baseline']['required_reviews']:
            replacement = next(r for r in new['baseline']['required_reviews']
                               if (r['role'], r['scope']) == (previous['role'], previous['scope']))
            require({k: v for k, v in previous.items() if k != 'reviewer'} ==
                    {k: v for k, v in replacement.items() if k != 'reviewer'},
                    'responsibility repair can change reviewer identities only')
    else:
        require(all(request in new['baseline']['required_reviews'] for request in old['baseline']['required_reviews']), 'review responsibilities cannot be removed; use scoped transfers')
    for key, deadline in old.get('review_deadlines', {}).items():
        require(new.get('review_deadlines', {}).get(key) == deadline, 'original review deadline cannot be renewed or removed')
    old_pair, new_pair = baseline_key(old['baseline']), baseline_key(new['baseline'])
    if old['baseline'] != new['baseline']:
        require(old_pair != new_pair, 'changed baseline requires a fresh version/snapshot')
        # A complete tuple stays reserved even when the rest of its review context is unusable.
        historical = {baseline_key(entry['baseline']) for entry in old['audit']
                      if has_baseline_tuple(entry.get('baseline'))}
        require(new_pair not in historical, 'historical version/snapshot cannot be reused')
    for key in ('reviews', 'transfers'):
        require(same_json(new[key][:len(old[key])], old[key]), key + ' history cannot be rewritten')
    for work in old['work_items']:
        updated = next((w for w in new['work_items'] if w['id'] == work['id']), None)
        require(updated is not None, 'work history cannot be deleted')
        require(not work.get('required', True) or updated.get('required', True),
                'required work cannot become optional')
    validate_new_cancellations(new, old)
    for issue in old['issues']:
        updated = next((i for i in new['issues'] if i['id'] == issue['id']), None)
        require(updated is not None, 'issue history cannot be deleted')
        for key in ('scope', 'severity', 'closure_criteria'):
            require(updated[key] == issue[key], 'original issue field cannot change: ' + key)
        for key in ('originators', 'aliases'):
            require(same_json(updated[key][:len(issue[key])], issue[key]), 'issue attribution cannot be rewritten')
    validate_new_originator_roles(new, old)
    monotonic(old['counters'], new['counters'])


def event(state, action, reason, previous=None, *, ledger_path=None):
    require(nonempty(reason), 'reason required')
    appends = {}
    for collection in ('reviews', 'transfers'):
        start = len(previous[collection]) if previous is not None else 0
        appends[collection + '_appended'] = [row['id'] for row in state[collection][start:]]
    if previous is not None and not current(previous['baseline'], state['baseline']):
        # Capture outstanding obligations against the outgoing declared files,
        # not merely the fact that an older review once received a binding.
        try:
            observed = freshness(previous, ledger_path)
        except (OSError, ValueError):
            observed = None
        limits = defaults()
        pending = final_dissent(previous, limits, review_authority(previous, limits, incoming=state['baseline']),
                                lambda review: fresh_binding(review, observed))
        appends['final_dissent_carried'] = [previous['reviews'][index]['id']
                                           for index in sorted(pending.values())]
    state['audit'].append({**appends, 'id': 'r' + str(state['revision']), 'revision': state['revision'],
                           'at': datetime.now(timezone.utc).isoformat(), 'action': action, 'reason': reason,
                           'operating_state': state['operating_state'],
                           'baseline': copy.deepcopy(state['baseline']),
                           'counters': copy.deepcopy(state['counters']),
                           'continuation': copy.deepcopy(state.get('continuation')),
                           'review_deadlines': copy.deepcopy(state.get('review_deadlines', {})),
                           'work_states': copy.deepcopy(state['work_items']),
                           'issue_states': [{k: i[k] for k in ('id', 'status', 'closed_by') if k in i} for i in state['issues']]})


def save(path, state, *, inspect_paths=True):
    validate(state, inspect_paths=inspect_paths)
    atomic_write(path, (json.dumps(state, indent=2, ensure_ascii=False) + '\n').encode('utf-8'))


def initialize(path, candidate, reason='initial baseline'):
    state = copy.deepcopy(candidate)
    require(distinct_core(state['baseline']), 'gated core representatives must have distinct identities')
    require('audit' not in state and 'revision' not in state, 'init revision/audit are helper-managed')
    state.update(revision=0, audit=[])
    event(state, 'init', reason)
    # Reject reserved declarations before the storage helper can create the lock.
    validate_review_write(state, path)
    with locked(path):
        require(not Path(path).exists(), 'ledger already exists; never reset it')
        delivery_declarations(state, path)
        validate_new_cancellations(state)
        validate_new_originator_roles(state)
        bind_new_reviews(state, ledger_path=path)
        result = readiness(state, path)
        save(path, state)
        return result


def update(path, candidate, expected_revision, reason):
    # A missing/empty lock is initialized by locked(); reject a candidate
    # that declares it before that persistent change, then recheck under CAS.
    try:
        initializes_lock = Path(str(path) + '.lock').stat().st_size == 0
    except FileNotFoundError:
        initializes_lock = True
    if initializes_lock:
        previous = validate(read_json(path), inspect_paths=False)
        require(type(expected_revision) is int and previous['revision'] == expected_revision,
                'stale expected revision')
        validate_review_write(candidate, path, previous)
    with locked(path):
        old = validate(read_json(path), inspect_paths=False)
        require(type(expected_revision) is int and old['revision'] == expected_revision, 'stale expected revision')
        new = copy.deepcopy(candidate)
        rejection_only = validate_review_write(new, path, old)
        transition(old, new)
        bind_new_reviews(new, len(old['reviews']), path, allow_unbound_rejection=rejection_only)
        new['revision'] += 1
        event(new, 'update', reason, old, ledger_path=path)
        result = readiness(new, path)
        save(path, new, inspect_paths=not rejection_only)
        return result


def repair_responsibilities(path, payload, expected_revision, reason, backup):
    """Migrate legacy role assignments, preserving the exact pre-migration file."""
    require(isinstance(payload, dict) and set(payload) == {'spec', 'plan', 'snapshot', 'required_reviews'},
            'repair input needs only spec, plan, snapshot and required_reviews')
    with locked(path):
        original = Path(path).read_bytes()
        old = validate(read_json(path))
        require(type(expected_revision) is int and old['revision'] == expected_revision, 'stale expected revision')
        new = copy.deepcopy(old)
        new['baseline'].update(copy.deepcopy(payload))
        validate(new)
        transition(old, new, repair_responsibilities=True)
        new['revision'] += 1
        event(new, 'repair-responsibilities', reason, old, ledger_path=path)
        new['audit'][-1]['previous_required_reviews'] = copy.deepcopy(old['baseline']['required_reviews'])
        result = readiness(new, path)
        backup = Path(backup)
        require(backup.resolve() != Path(path).resolve(), 'backup cannot replace ledger')
        backup.parent.mkdir(parents=True, exist_ok=True)
        # Request owner-only permissions at creation, not after the file is visible.
        binary = getattr(os, 'O_BINARY', 0)
        with open(backup, 'xb',
                  opener=lambda name, flags: os.open(name, flags | binary, 0o600)) as stream:
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
        save(path, new)
        return result


def repair_originator_role(path, payload, expected_revision, reason):
    """Preserve a legacy originator verbatim and append a sourced role correction."""
    with locked(path):
        old = validate(read_json(path))
        require(type(expected_revision) is int and old['revision'] == expected_revision, 'stale expected revision')
        issues = {i['id']: i for i in old['issues']}
        origin = role_repair_target(issues, payload)
        issue = issues[payload['id']]
        key = payload['id'], payload['originator_index']
        require(not nonempty(origin.get('role')) and key not in originator_role_repairs(old),
                'originator role repair only applies to an unresolved role')
        if 'role' not in origin:
            authority = review_authority(old, defaults())
            reviews = [r for r in old['reviews'] if current(r, old['baseline']) and authority.applicable_review(r)]
            _, eligible = applicable_issue_reviews(issue, authority, reviews, reopening_revisions(old))
            require(len(inferred_originator_roles(origin['reviewer'], issue['scope'], eligible, authority)) != 1,
                    'originator role already resolves from issue-specific evidence')
        new = copy.deepcopy(old)
        new['revision'] += 1
        event(new, 'repair-originator-role', reason, old)
        new['audit'][-1]['originator_role_repair'] = copy.deepcopy(payload)
        result = readiness(new, path)
        save(path, new)
        return result


def stopped_reference(state):
    """Find the original event in the current uninterrupted stopped interval."""
    index = len(state['audit']) - 1
    while index >= 0 and state['audit'][index].get('operating_state') == state['operating_state']:
        index -= 1
    if index >= 0 and ('operating_state' not in state['audit'][index]
                       or index == len(state['audit']) - 1):
        return 'legacy:' + str(state['audit'][index]['revision']), None
    stopped = state['audit'][index + 1]
    return stopped['id'], stopped['reason']


def resume(path, payload, expected_revision, reason):
    """Record a scoped resume claim, never authority or approval in its own right."""
    required = {'stop_ref', 'prior_cause', 'changed_condition', 'evidence', 'authority'}
    require(isinstance(payload, dict) and required <= set(payload) <= required | {'quota_ready'},
            'resume needs stop_ref, prior_cause, changed_condition, evidence and authority')
    fields(payload, ('stop_ref', 'prior_cause', 'changed_condition', 'evidence'), 'resume')
    fields(payload['authority'], ('source', 'scope'), 'resume authority claim')
    require(set(payload['authority']) == {'source', 'scope'}, 'unknown resume authority fields')
    require('quota_ready' not in payload or payload['quota_ready'] is True,
            'quota_ready must explicitly claim true')
    with locked(path):
        old = validate(read_json(path))
        require(type(expected_revision) is int and old['revision'] == expected_revision, 'stale expected revision')
        require(old['operating_state'] in ('STOP_HOLD', 'PAUSED'), 'resume requires STOP_HOLD or PAUSED')
        reference, cause = stopped_reference(old)
        require(payload['stop_ref'] == reference, 'resume must reference original stopped audit event: ' + reference)
        require(cause is None or payload['prior_cause'] == cause, 'resume must preserve original stop cause')
        require(payload['authority']['scope'] == old['task_id'], 'resume authority must name exact task scope')
        require(old['operating_state'] != 'PAUSED' or payload.get('quota_ready') is True,
                'PAUSED resume requires explicit quota_ready claim; coordinator must verify actual quota')
        new = copy.deepcopy(old)
        new['operating_state'] = 'ACTIVE'
        transition(old, new, resuming=True)
        new['revision'] += 1
        event(new, 'resume', reason, old)
        new['audit'][-1]['resume'] = {**copy.deepcopy(payload), 'prior_state': old['operating_state']}
        result = readiness(new, path)
        save(path, new)
        return result


def mutate(path, action, expected_revision, reason, payload=None, *, counter_name=None,
           key=None, amount=1, phase='both'):
    """Apply a narrow change to the current document in one locked transaction."""
    # add-issue only appends OPEN/CONTESTED metadata, never paths or evidence.
    # Validate the record structure but let readiness report native path drift.
    issue_append_only = action == 'add-issue'
    with locked(path):
        old = validate(read_json(path), inspect_paths=action != 'record-review' and not issue_append_only)
        require(type(expected_revision) is int and old['revision'] == expected_revision,
                'stale expected revision')
        new = copy.deepcopy(old)
        if action in ('record-review', 'add-issue', 'update-issue'):
            require(isinstance(payload, dict), 'operation input must be an object')
            allowed = {
                'record-review': {'id', 'reviewer', 'role', 'scope', 'spec', 'plan', 'snapshot',
                                  'evidence', 'verdict', 'directly_verified', 'issues', 'verified_at'},
                'add-issue': {'id', 'scope', 'severity', 'status', 'closure_criteria', 'aliases', 'originators'},
                'update-issue': {'id', 'status', 'closed_by', 'append_aliases', 'append_originators'},
            }[action]
            require(set(payload) <= allowed, 'unknown operation input fields')
            if action == 'record-review':
                new['reviews'].append(copy.deepcopy(payload))
            elif action == 'add-issue':
                require(payload.get('status') in ('OPEN', 'CONTESTED'), 'new issue must start open or contested')
                new['issues'].append(copy.deepcopy(payload))
            else:
                require(nonempty(payload.get('id')), 'issue ID required')
                issue = next((i for i in new['issues'] if i['id'] == payload['id']), None)
                require(issue is not None, 'unknown issue ID')
                require(len(payload) > 1, 'issue update needs a change')
                for name in ('status', 'closed_by'):
                    if name in payload:
                        issue[name] = copy.deepcopy(payload[name])
                for name in ('aliases', 'originators'):
                    extra = payload.get('append_' + name, [])
                    require(isinstance(extra, list), 'appended issue attribution must be a list')
                    issue[name].extend(copy.deepcopy(extra))
        elif action == 'consume-budget':
            require(counter_name in COUNTERS + ('defects', 'recoveries'), 'unknown counter')
            require(type(amount) is int and amount > 0, 'amount must be a positive integer')
            require(phase in ('reserve', 'use', 'both'), 'invalid budget phase')
            grouped = counter_name in ('defects', 'recoveries')
            require(nonempty(key) if grouped else key is None, 'counter key required only for grouped counters')
            target = new['counters'][counter_name]
            if grouped:
                target = target.setdefault(key, {'reserved': 0, 'used': 0})
            targets = [target]
            if counter_name == 'recoveries':
                targets.append(new['counters']['recovery_total'])
            for target in targets:
                for field in ('reserved', 'used'):
                    if phase == 'both' or (phase == 'reserve' and field == 'reserved') or (phase == 'use' and field == 'used'):
                        target[field] += amount
        else:
            raise ValueError('unknown mutation action')
        rejection_only = validate_review_write(new, path, old) if action == 'record-review' else False
        if action != 'record-review':
            validate(new, inspect_paths=not issue_append_only)
        transition(old, new)
        bind_new_reviews(new, len(old['reviews']), path, allow_unbound_rejection=rejection_only)
        new['revision'] += 1
        event(new, action, reason, old)
        result = readiness(new, path)
        save(path, new, inspect_paths=not (rejection_only or issue_append_only))
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    operations = ('record-review', 'add-issue', 'update-issue', 'consume-budget', 'repair-originator-role')
    for name in ('init', 'update', 'check', 'repair-responsibilities', 'resume') + operations:
        command = sub.add_parser(name)
        command.add_argument('--ledger', required=True, type=Path)
        if name == 'check':
            command.add_argument('--stage', choices=('gate', 'delivery'), default='delivery')
        if name not in ('check', 'consume-budget'):
            command.add_argument('--input', required=True, type=Path)
        if name != 'check':
            command.add_argument('--reason', required=True)
        if name in ('update', 'repair-responsibilities', 'resume') or name in operations:
            command.add_argument('--expected-revision', required=True, type=int)
        if name == 'repair-responsibilities':
            command.add_argument('--backup', required=True, type=Path)
        if name == 'consume-budget':
            command.add_argument('--counter', required=True, choices=COUNTERS + ('defects', 'recoveries'))
            command.add_argument('--key')
            command.add_argument('--amount', type=int, default=1)
            command.add_argument('--phase', choices=('reserve', 'use', 'both'), default='both')
    args = parser.parse_args(argv)
    try:
        if args.action == 'init':
            result = initialize(args.ledger, read_json(args.input), args.reason)
        elif args.action == 'update':
            result = update(args.ledger, read_json(args.input), args.expected_revision, args.reason)
        elif args.action == 'repair-responsibilities':
            result = repair_responsibilities(args.ledger, read_json(args.input), args.expected_revision,
                                             args.reason, args.backup)
        elif args.action == 'repair-originator-role':
            result = repair_originator_role(args.ledger, read_json(args.input), args.expected_revision, args.reason)
        elif args.action == 'resume':
            result = resume(args.ledger, read_json(args.input), args.expected_revision, args.reason)
        elif args.action == 'consume-budget':
            result = mutate(args.ledger, args.action, args.expected_revision, args.reason,
                            counter_name=args.counter, key=args.key, amount=args.amount, phase=args.phase)
        elif args.action in operations:
            result = mutate(args.ledger, args.action, args.expected_revision, args.reason, read_json(args.input))
        else:
            result = readiness(read_json(args.ledger), args.ledger)
        # Keep stdout parseable even when the host cannot encode the result's Unicode.
        print(json.dumps(result, ensure_ascii=True))
        return 1 if args.action == 'check' and result[args.stage] != 'PASS' else 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({'valid': False, 'error': str(error)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
