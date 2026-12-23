"""Transactional CLI activation and conservative workspace leases (no task content)."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from time import monotonic, time

import ct_storage


DOT_LEASE_SECONDS = 20 * 60
_LEGACY_DOT_LEASE_SECONDS = 10 * 60
_RELEASED_STATES = ('ACKNOWLEDGED', 'NOT_STARTED')


def new_dot_lease():
    return {'lease_expires_at': time() + DOT_LEASE_SECONDS,
            'lease_started_tick': monotonic(),
            'lease_duration_seconds': DOT_LEASE_SECONDS}


def dot_lease_remaining(metadata):
    if not isinstance(metadata, dict):
        raise StateError('STATE_UNAVAILABLE')
    if metadata.get('lease_released_for_handoff') is True:
        return 0
    if 'lease_expires_at' not in metadata and 'lease_started_tick' not in metadata:
        # Pre-upgrade runs have no age that can be safely used to grant more time.
        return 0
    expires_at = metadata.get('lease_expires_at')
    started_tick = metadata.get('lease_started_tick')
    duration = metadata.get('lease_duration_seconds', _LEGACY_DOT_LEASE_SECONDS)
    if any(type(value) not in (int, float) or not 0 <= value < 10**12
           for value in (expires_at, started_tick)):
        raise StateError('STATE_UNAVAILABLE')
    if type(duration) is not int or not 1 <= duration <= DOT_LEASE_SECONDS:
        raise StateError('STATE_UNAVAILABLE')
    elapsed = monotonic() - started_tick
    if elapsed < 0:
        return 0
    # Existing reservations retain their original limit even if the wall clock moves.
    return max(0, min(expires_at - time(), duration - elapsed))


def run_holds_lease(row):
    if row['state'] in _RELEASED_STATES:
        return False
    return row['provider'] != 'dot' or dot_lease_remaining(json.loads(row['metadata'])) > 0


class StateError(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Store:
    def __init__(self, native_state):
        self.path = Path(native_state).absolute().parent / 'cli-workers.sqlite3'

    @contextmanager
    def transaction(self, *, create=True):
        if not create and not self.path.exists():
            yield None
            return
        ct_storage.reject_links(self.path, Path(self.path.anchor))
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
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
                connection.execute('''CREATE TABLE IF NOT EXISTS activations (
                    platform TEXT NOT NULL, chat TEXT NOT NULL, workspace TEXT NOT NULL,
                    provider TEXT NOT NULL, enabled INTEGER NOT NULL, epoch INTEGER NOT NULL,
                    PRIMARY KEY(platform,chat,workspace,provider))''')
                connection.execute('''CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY, platform TEXT NOT NULL, chat TEXT NOT NULL,
                    workspace TEXT NOT NULL, provider TEXT NOT NULL, work_item_id TEXT NOT NULL,
                    variant TEXT NOT NULL, state TEXT NOT NULL, stopped INTEGER NOT NULL,
                    requested_model TEXT NOT NULL, conversation_id TEXT, metadata TEXT NOT NULL)''')
                connection.execute('''CREATE TABLE IF NOT EXISTS dot_preferences (
                    platform TEXT NOT NULL, chat TEXT NOT NULL, workspace TEXT NOT NULL,
                    provider TEXT NOT NULL, model TEXT, reasoning_effort TEXT, selection_id TEXT,
                    models TEXT, PRIMARY KEY(platform,chat,workspace,provider))''')
                connection.execute('PRAGMA user_version=1')
            else:
                connection.execute('BEGIN')
                version = connection.execute('PRAGMA user_version').fetchone()[0]
                # A rolled-back initial write can leave an empty database file.
                if version == 0 and not connection.execute('SELECT 1 FROM sqlite_schema LIMIT 1').fetchone():
                    yield None
                    return
                if version != 1:
                    raise StateError('STATE_SCHEMA_UNSUPPORTED')
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def activation(self, connection, owner):
        if connection is None:
            return {'enabled': False, 'epoch': 0}
        row = connection.execute('''SELECT enabled,epoch FROM activations
            WHERE platform=? AND chat=? AND workspace=? AND provider=?''', owner).fetchone()
        return {'enabled': bool(row['enabled']), 'epoch': row['epoch']} if row else {'enabled': False, 'epoch': 0}

    def set_activation(self, connection, owner, enabled):
        old = self.activation(connection, owner)
        epoch = old['epoch'] + (old['enabled'] != enabled)
        connection.execute('INSERT OR REPLACE INTO activations VALUES (?,?,?,?,?,?)',
                           (*owner, int(enabled), epoch))
        return {'enabled': enabled, 'epoch': epoch}

    def dot_settings(self, connection, owner):
        if connection is None or not connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='dot_preferences'").fetchone():
            return None
        row = connection.execute('''SELECT model,reasoning_effort FROM dot_preferences
            WHERE platform=? AND chat=? AND workspace=? AND provider=?''', owner).fetchone()
        if row is None or not row['model'] or not row['reasoning_effort']:
            return None
        return dict(row)

    def begin_dot_selection(self, connection, owner, token):
        connection.execute('''INSERT INTO dot_preferences
            (platform,chat,workspace,provider,selection_id) VALUES (?,?,?,?,?)
            ON CONFLICT(platform,chat,workspace,provider) DO UPDATE SET
            selection_id=excluded.selection_id,models=NULL''', (*owner, token))

    def set_dot_catalog(self, connection, owner, token, models):
        updated = connection.execute('''UPDATE dot_preferences SET models=?
            WHERE platform=? AND chat=? AND workspace=? AND provider=? AND selection_id=?''',
                                     (json.dumps(models), *owner, token))
        if updated.rowcount != 1:
            raise StateError('DOT_SELECTION_STALE')

    def dot_catalog(self, connection, owner, token):
        row = connection.execute('''SELECT models FROM dot_preferences WHERE platform=? AND chat=?
            AND workspace=? AND provider=? AND selection_id=?''', (*owner, token)).fetchone()
        if row is None or row['models'] is None:
            raise StateError('DOT_SELECTION_STALE')
        return json.loads(row['models'])

    def clear_dot_selection(self, connection, owner, token=None):
        connection.execute('''UPDATE dot_preferences SET selection_id=NULL,models=NULL
            WHERE platform=? AND chat=? AND workspace=? AND provider=? AND (? IS NULL OR selection_id=?)''',
                           (*owner, token, token))

    def set_dot_settings(self, connection, owner, settings):
        if settings != self.dot_settings(connection, owner):
            connection.execute('''UPDATE dot_preferences SET model=?,reasoning_effort=?
                WHERE platform=? AND chat=? AND workspace=? AND provider=?''',
                               (settings['model'], settings['reasoning_effort'], *owner))
            connection.execute('''UPDATE activations SET epoch=epoch+1
                WHERE platform=? AND chat=? AND workspace=? AND provider=? AND enabled=1''', owner)

    def active_count(self, connection, owner):
        return len(self.active_runs(connection, owner))

    def active_runs(self, connection, owner):
        if connection is None:
            return []
        rows = connection.execute('''SELECT run_id, state, provider, metadata FROM runs WHERE platform=? AND chat=?
            AND workspace=? AND provider=? AND state NOT IN ('ACKNOWLEDGED','NOT_STARTED') ORDER BY run_id''', owner)
        return [{'run_id': row['run_id'], 'state': row['state']} for row in rows if run_holds_lease(row)]

    def dot_room_holder(self, connection, owner):
        if connection is None:
            return None
        rows = connection.execute("""SELECT run_id, platform, chat, workspace, state, stopped, metadata FROM runs
            WHERE provider='dot' AND state NOT IN ('ACKNOWLEDGED','NOT_STARTED') ORDER BY run_id""")
        for row in rows:
            remaining = dot_lease_remaining(json.loads(row['metadata']))
            if remaining > 0:
                return {'run_id': row['run_id'], 'state': row['state'], 'workspace': row['workspace'],
                        'same_chat': (row['platform'], row['chat']) == owner[:2],
                        'can_handoff': row['state'] == 'NEEDS_ACK' and row['stopped'] == 1,
                        'lease_remaining_seconds': remaining}
        return None

    def release_dot_for_handoff(self, connection, run_id):
        row = self.run(connection, run_id)
        if row['provider'] != 'dot' or row['state'] != 'NEEDS_ACK' or row['stopped'] != 1:
            raise StateError('STATE_UNAVAILABLE')
        metadata = row['metadata']
        metadata['lease_released_for_handoff'] = True
        connection.execute('UPDATE runs SET metadata=? WHERE run_id=?',
                           (json.dumps(metadata, sort_keys=True), run_id))

    def workspace_busy(self, connection, workspace):
        if connection is None:
            return False
        # Also guard overlapping non-Git cwd roots. Real Git worktrees are disjoint.
        prefix = workspace.rstrip('/\\') + '/'
        rows = connection.execute("""SELECT workspace, state, provider, metadata FROM runs
            WHERE state NOT IN ('ACKNOWLEDGED','NOT_STARTED')""")
        for row in rows:
            other = row['workspace']
            if (other == workspace or other.startswith(prefix) or workspace.startswith(other.rstrip('/\\') + '/')
                    ) and run_holds_lease(row):
                return True
        return False

    def run(self, connection, run_id, *, parse_metadata=True):
        row = connection.execute('SELECT * FROM runs WHERE run_id=?', (run_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        if parse_metadata:
            result['metadata'] = json.loads(result['metadata'])
        return result

    def reserve(self, connection, owner, payload, metadata):
        if self.run(connection, payload['run_id'], parse_metadata=False) is not None:
            raise StateError('RUN_ID_USED')
        if self.workspace_busy(connection, owner[2]):
            raise StateError('WORKSPACE_BUSY')
        connection.execute('INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                           (payload['run_id'], *owner, payload['work_item_id'], payload['variant'],
                            'RUNNING', 0, payload['model'], None,
                            json.dumps(metadata, sort_keys=True)))

    def mark_dot_submitting(self, connection, run_id):
        row = self.run(connection, run_id)
        if (row is None or row['provider'] != 'dot' or row['state'] != 'RUNNING'
                or row['metadata'].get('submitted') is not False):
            raise StateError('STATE_UNAVAILABLE')
        metadata = row['metadata']
        metadata['submitted'] = True
        connection.execute('UPDATE runs SET metadata=? WHERE run_id=?',
                           (json.dumps(metadata, sort_keys=True), run_id))

    def dot_resume_used(self, connection, owner, predecessor, item_ids, *, except_run=None):
        rows = connection.execute('''SELECT run_id,metadata FROM runs WHERE platform=? AND chat=?
            AND workspace=? AND provider=? AND state!='NOT_STARTED' ''', owner)
        for row in rows:
            if row['run_id'] == except_run:
                continue
            metadata = json.loads(row['metadata'])
            if not isinstance(metadata, dict):
                raise StateError('STATE_UNAVAILABLE')
            if metadata.get('resume_run_id') == predecessor and metadata.get('submitted') is True:
                contracts = metadata.get('item_contracts')
                if not isinstance(contracts, dict):
                    raise StateError('STATE_UNAVAILABLE')
                if item_ids.intersection(contracts):
                    return True
        return False

    def dot_name_conflict(self, connection, task_name, root_batch_id):
        rows = connection.execute("SELECT run_id,metadata FROM runs WHERE provider='dot'")
        for row in rows:
            if row['run_id'] == root_batch_id:
                continue
            metadata = json.loads(row['metadata'])
            if not isinstance(metadata, dict) or not isinstance(metadata.get('reported_task_names', []), list):
                raise StateError('STATE_UNAVAILABLE')
            if not metadata.get('resume_run_id') and task_name in metadata.get('reported_task_names', []):
                return True
        return False

    def finish(self, connection, run_id, *, stopped, reason, conversation_id=None, not_started=False,
               dot_items=None, dot_names=None):
        row = self.run(connection, run_id)
        metadata = row['metadata']
        metadata['reason'] = reason
        if dot_items is not None:
            metadata['dot_items'] = dot_items
        if dot_names is not None:
            metadata['reported_task_names'] = sorted(set(metadata.get('reported_task_names', [])) | set(dot_names))
        state = 'NOT_STARTED' if not_started else 'NEEDS_ACK' if stopped else 'UNKNOWN'
        connection.execute('UPDATE runs SET state=?,stopped=?,conversation_id=?,metadata=? WHERE run_id=?',
                           (state, int(stopped), conversation_id, json.dumps(metadata, sort_keys=True), run_id))

    def acknowledge(self, connection, run_id, evidence, current, *, dot_changes=None, guard_observed=None):
        row = self.run(connection, run_id)
        metadata = row['metadata']
        metadata['ack'] = {'evidence': evidence, 'observed': current}
        if dot_changes is not None:
            metadata['ack']['git_changes'] = dot_changes
        if guard_observed is not None:
            metadata['ack']['guard_observed'] = guard_observed
        conversation_id = row['conversation_id'] if row['stopped'] else None
        connection.execute("""UPDATE runs SET state='ACKNOWLEDGED',stopped=1,
            conversation_id=?,metadata=? WHERE run_id=?""",
                           (conversation_id, json.dumps(metadata, sort_keys=True), run_id))

    def run_lock(self, run_id):
        # run_id is validated by the controller; hashing is defense in depth.
        import hashlib
        return self.path.parent / 'cli-worker-locks' / hashlib.sha256(run_id.encode('utf-8')).hexdigest()
