"""Official Agy CLI adapter. Provider wire data stays outside the shared store."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import time

import ct_cli_process as process

_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,159}\Z')
_REASONING_SUFFIX = re.compile(r'\s*\((?:minimal|low|medium|high|xhigh|x-high|max|maximum)\)\s*$', re.I)
_MAX_SETTINGS = 262_144
_PROBE_TIMEOUT = 25
_CLI_ENVIRONMENT = {
    'APPDATA', 'COMMONPROGRAMFILES', 'COMSPEC', 'HOME', 'HOMEDRIVE', 'HOMEPATH',
    'LOCALAPPDATA', 'PATH', 'PATHEXT', 'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
    'SYSTEMDRIVE', 'SYSTEMROOT', 'TEMP', 'TMP', 'USERPROFILE', 'WINDIR',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
}
_PROXY_URLS = {'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'}
_PROTECTED_READS = ('.agents', '.aws', '.claude', '.codex', '.config/gcloud', '.gemini',
                    '.git-credentials', '.gnupg', '.kube', '.netrc', '.ssh')


_SEARCH_TOOL = 'mcp(agy-fast_fast/*)'
_UNTRUSTED_RESPONSE_LIMIT = 1024 * 1024
_KEEP_EVENT_KINDS = frozenset({'init', 'result'})


def _read_only_allow(rule):
    return (rule == _SEARCH_TOOL
            or (rule.startswith('read_file(') and rule.endswith(')') and len(rule) > len('read_file()')))


def _keep_event(event):
    kind = event.get('type', event.get('event'))
    return isinstance(kind, str) and kind in _KEEP_EVENT_KINDS


def _compact_stdout_line(line):
    return process.compact_json_line(line, _keep_event)


class AdapterError(RuntimeError):
    def __init__(self, reason):
        self.reason = reason
        self.stopped = True
        self.started = False
        super().__init__(reason)


def _inside(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def find_executable(workspace, env, home):
    """Resolve a direct installed binary, never a project executable or shell shim."""
    workspace = Path(workspace).resolve(strict=True)
    directories = []
    if os.name == 'nt':
        local = env.get('LOCALAPPDATA')
        if local and Path(local).is_absolute():
            directories.append(Path(local) / 'agy' / 'bin')
    for value in env.get('PATH', '').split(os.pathsep):
        value = value.strip().strip('"')
        if value and Path(value).is_absolute():
            directories.append(Path(value))
    directories.append(Path(home) / '.local' / 'bin')
    name = 'agy.exe' if os.name == 'nt' else 'agy'
    for directory in directories:
        candidate = directory / name
        try:
            resolved = candidate.resolve(strict=True)
            if (_inside(candidate.absolute(), workspace) or _inside(resolved, workspace)
                    or not resolved.is_file() or (os.name != 'nt' and not os.access(resolved, os.X_OK))):
                continue
        except (OSError, RuntimeError):
            continue
        return resolved
    raise AdapterError('CLI_NOT_FOUND')


def _child_environment(workspace, env):
    """Give the official CLI local paths and routing, never the Leader's auth variables."""
    child = {}
    for key, value in env.items():
        name = key.upper()
        if name not in _CLI_ENVIRONMENT:
            continue
        if not isinstance(value, str) or '\0' in value or (name in child and child[name] != value):
            raise AdapterError('CLI_ENVIRONMENT_UNAVAILABLE')
        if name in _PROXY_URLS and '@' in value:
            raise AdapterError('CLI_ENVIRONMENT_UNAVAILABLE')
        child[name] = value
    if 'PATH' in child:
        directories = []
        for raw in child['PATH'].split(os.pathsep):
            path = Path(raw.strip().strip('"'))
            if path.is_absolute() and not path.resolve().is_relative_to(workspace):
                directories.append(str(path))
        child['PATH'] = os.pathsep.join(directories)
    return child


def _invocation(executable, workspace, env, argv, stdin=b'', *, stdout_filter=None):
    executable, workspace = Path(executable), Path(workspace)
    if (not executable.is_absolute() or not executable.is_file() or not workspace.is_absolute()
            or not workspace.is_dir() or _inside(executable.resolve(), workspace.resolve())
            or (os.name == 'nt' and executable.suffix.lower() != '.exe')):
        raise AdapterError('INVALID_EXECUTABLE')
    return process.Invocation(executable, tuple(argv), workspace,
                              _child_environment(workspace.resolve(), env), stdin, stdout_filter)


def _json(payload):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = value
        return result
    return json.loads(payload, object_pairs_hook=pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError('nonfinite')))


def _probe(executable, workspace, env, argv):
    capture = process.start(_invocation(executable, workspace, env, argv)).wait(_PROBE_TIMEOUT)
    if not capture.stopped:
        raise AdapterError('PROBE_NOT_STOPPED')  # never retried: the first probe may still run
    if (capture.reason != 'EXITED' or capture.returncode != 0
            or len(capture.stdout) > process.STDOUT_LIMIT):
        raise AdapterError('PROBE_FAILED')
    return capture.stdout.decode('utf-8', errors='strict')


def _models(text):
    models = []
    ids = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split('\t')
        if len(parts) != 2:
            raise AdapterError('INVALID_MODEL_CATALOG')
        model, label = (part.strip() for part in parts)
        if not _ID.fullmatch(model) or model in ids or not label or len(label) > 500 or len(models) >= 1000:
            raise AdapterError('INVALID_MODEL_CATALOG')
        ids.add(model)
        models.append({'id': model, 'label': label, 'quota_group': None, 'remaining_fraction': None})
    if not models:
        raise AdapterError('INVALID_MODEL_CATALOG')
    return models


def _label(value):
    return ' '.join(_REASONING_SUFFIX.sub('', value).casefold().split())


def _quota(payload, models):
    if not isinstance(payload, dict) or payload.get('status') != 'SUCCESS':
        raise ValueError('usage unsuccessful')
    groups = payload['command']['data']['groups']
    if not isinstance(groups, list) or len(groups) > 1000:
        raise ValueError('invalid groups')
    result = []
    matches = {model['id']: [] for model in models}
    seen = set()
    for index, group in enumerate(groups):
        if not isinstance(group, dict):
            raise ValueError('invalid group')
        identity = group.get('id', group.get('name', f'group-{index + 1}'))
        if not isinstance(identity, str) or not identity or len(identity) > 500 or identity in seen:
            raise ValueError('invalid group identity')
        seen.add(identity)
        explicit = group.get('models', group.get('model_ids', []))
        if not isinstance(explicit, list):
            raise ValueError('invalid model mapping')
        explicit_ids = []
        for value in explicit:
            identity_value = value.get('id') if isinstance(value, dict) else value
            if not isinstance(identity_value, str) or not _ID.fullmatch(identity_value):
                raise ValueError('invalid model mapping')
            explicit_ids.append(identity_value)
        description = group.get('description', '')
        if not isinstance(description, str) or len(description) > 20000:
            raise ValueError('invalid description')
        prefix = 'Models within this group:'
        labels = set()
        if description.startswith(prefix):
            labels = {_label(value.strip()) for value in description[len(prefix):].split(',') if value.strip()}
        buckets = group.get('buckets')
        fractions, safe_buckets = [], []
        if not isinstance(buckets, list) or not buckets:
            raise ValueError('invalid buckets')
        for bucket in buckets:
            if not isinstance(bucket, dict):
                raise ValueError('invalid bucket')
            fraction = bucket.get('remaining_fraction')
            if (isinstance(fraction, bool) or not isinstance(fraction, (int, float))
                    or not math.isfinite(fraction) or not 0 <= fraction <= 1):
                raise ValueError('invalid fraction')
            reset = bucket.get('reset_time')
            if reset is not None and not isinstance(reset, (str, int, float)):
                raise ValueError('invalid reset')
            fractions.append(float(fraction))
            safe_buckets.append({'remaining_fraction': float(fraction), 'reset_time': reset})
        remaining = min(fractions)
        result.append({'id': identity, 'remaining_fraction': remaining, 'buckets': safe_buckets})
        for model in models:
            if model['id'] in explicit_ids or _label(model['label']) in labels:
                matches[model['id']].append((identity, remaining))
    for model in models:
        mapped = matches[model['id']]
        if len(mapped) == 1:
            model['quota_group'], model['remaining_fraction'] = mapped[0]
    return result


def inspect(executable, workspace, env):
    for attempt in range(2):
        try:
            models = _models(_probe(executable, workspace, env, ('models',)))
            break
        except process.ProcessError as exc:
            if exc.reason == 'UNSUPPORTED_PLATFORM':
                raise AdapterError('UNSUPPORTED_PLATFORM') from None
            if attempt == 0 and getattr(exc, 'stopped', False) is True:
                time.sleep(1)
                continue
            raise AdapterError('MODELS_UNAVAILABLE') from None
        except AdapterError as exc:
            if attempt == 0 and exc.reason in ('PROBE_FAILED', 'INVALID_MODEL_CATALOG'):
                time.sleep(1)
                continue
            raise AdapterError('MODELS_UNAVAILABLE') from None
        except (UnicodeError, ValueError):
            if attempt == 0:
                time.sleep(1)
                continue
            raise AdapterError('MODELS_UNAVAILABLE') from None
    quota_status, groups = 'UNKNOWN', []
    try:
        payload = _json(_probe(executable, workspace, env,
            ('--print', '/usage', '--output-format', 'json', '--print-timeout', '20s')))
        groups = _quota(payload, models)
        quota_status = 'AVAILABLE'
    except (AdapterError, process.ProcessError, UnicodeError, ValueError, KeyError, TypeError):
        # Failed usage must not make a formerly assigned partial group look known.
        for model in models:
            model['quota_group'] = model['remaining_fraction'] = None
    return {'models': models, 'quota_groups': groups, 'quota_status': quota_status,
            'permission_guarantee': 'ADVISORY', 'read_only_enforced': False}


def _settings(home, can_write, can_shell=False):
    path = Path(home) / '.gemini' / 'antigravity-cli' / 'settings.json'
    permissions = {}
    if path.exists():
        try:
            if path.stat().st_size > _MAX_SETTINGS:
                raise ValueError('oversized settings')
            settings = _json(path.read_text(encoding='utf-8'))
            if not isinstance(settings, dict):
                raise ValueError('invalid settings')
            permissions = settings.get('permissions', {})
            if not isinstance(permissions, dict):
                raise ValueError('invalid permissions')
            permissions = dict(permissions)
            for key in ('allow', 'ask', 'deny'):
                value = permissions.get(key, [])
                if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                    raise ValueError('unknown permissions')
        except (OSError, UnicodeError, ValueError):
            raise AdapterError('PERMISSIONS_UNVERIFIED') from None
    denies = list(permissions.get('deny', []))
    allows = list(permissions.get('allow', []))
    if not can_write:
        allows = [rule for rule in allows if _read_only_allow(rule)]
    # agy's built-in read-only search. Other MCP tools need a confirmation print mode refuses.
    if _SEARCH_TOOL not in allows:
        allows.append(_SEARCH_TOOL)
    # Shell roles get the terminal with the user's full rights (user decision 2026-12-03): agy's
    # --sandbox does not confine command writes, and print mode would refuse every confirmation.
    # Only writer roles get it: a review role (even ct-reviewer-verify) must not change what it reviews.
    terminal = can_shell and can_write
    if terminal and 'command(*)' not in allows:
        allows.append('command(*)')
    permissions['allow'] = allows
    restrictions = ['execute_url(*)'] if terminal else ['command(*)', 'unsandboxed(*)', 'execute_url(*)']
    restrictions.extend('read_file(' + (Path(home) / path).as_posix() + ')' for path in _PROTECTED_READS)
    if not can_write:
        restrictions.append('write_file(*)')
    for rule in restrictions:
        if rule not in denies:
            denies.append(rule)
    permissions['deny'] = denies
    return {'allowNonWorkspaceAccess': False, 'permissions': permissions}


def prepare(executable, workspace, env, home, *, prompt, model, conversation_id, timeout, can_write, can_shell):
    if (not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode('utf-8')) > 800000
            or not isinstance(model, str) or not _ID.fullmatch(model)
            or (conversation_id is not None and (not isinstance(conversation_id, str) or not _ID.fullmatch(conversation_id)))
            or isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or not 0 < timeout <= 86400
            or type(can_write) is not bool or type(can_shell) is not bool):
        raise AdapterError('INVALID_INVOCATION')
    argv = ['--input-format', 'stream-json', '--output-format', 'stream-json',
            '--model', model, '--print-timeout', f'{timeout:g}s', '--disable-slash-commands', '--sandbox',
            '--settings', json.dumps(_settings(home, can_write, can_shell), ensure_ascii=True, separators=(',', ':'))]
    if can_write:
        # Print mode cannot answer confirmations and agy asks one for every edit_file call.
        # Other MCP tools, non-workspace file tools and protected file reads stay denied by the settings.
        argv += ['--mode', 'accept-edits']
    if conversation_id is not None:
        argv += ['--conversation', conversation_id]
    if can_shell and can_write:
        prompt += ('\n\nThis CLI turn can run terminal commands: run the checks yourself and report the '
                   'exact commands and outputs. Never start another agent or AI CLI.')
    elif can_shell:
        prompt += '\n\nThis CLI turn has file tools only. Report terminal checks for the Leader to run.'
    event = {'event': 'user', 'message': {'content': prompt}}
    payload = (json.dumps(event, ensure_ascii=False) + '\n').encode('utf-8')
    return _invocation(executable, workspace, env, argv, payload,
                       stdout_filter=_compact_stdout_line)


def _tool_issue(events):
    """Return (fatal reason or None, counts). A blocked or failed call is the guard working, not a
    failed turn: the worker can recover, and the Leader verifies the actual changes anyway."""
    nested_tools = {'task', 'spawn_agent', 'invoke_subagent', 'delegate', 'subagent', 'agent'}
    counts = {'denied': 0, 'failed': 0}
    for event in events:
        if event.get('event') != 'step_update':
            continue
        step = event.get('step_update')
        if not isinstance(step, dict):
            return 'INVALID_OUTPUT', counts
        subagents = step.get('subagent_info')
        tool = step.get('tool_name', '')
        if (isinstance(subagents, dict) and subagents.get('subagents')
                or isinstance(tool, str) and tool.casefold() in nested_tools):
            return 'NESTED_EXECUTION', counts
        info = step.get('tool_info')
        error = info.get('error') if isinstance(info, dict) else None
        if error:
            message = json.dumps(error).casefold()
            if re.search(r'permission[ _-](?:denied|required)|requires approval|tool call denied', message):
                counts['denied'] += 1
            else:
                counts['failed'] += 1
    return None, counts


def decode(capture, *, workspace, model, conversation_id):
    result = {'status': 'ERROR', 'reason': 'INVALID_OUTPUT', 'requested_model': model,
              'effective_model': None, 'conversation_id': None, 'response': None,
              'permission_guarantee': 'ADVISORY'}
    def failed(reason):
        result['reason'] = reason
        return result
    if not capture.stopped:
        return failed('TREE_UNCONFIRMED')
    if capture.reason != 'EXITED':
        return failed(capture.reason)
    try:
        if len(capture.stdout) > process.STDOUT_LIMIT:
            return failed('OUTPUT_LIMIT')
        lines = (line.removesuffix('\r') for line in capture.stdout.decode('utf-8').split('\n'))
        events = [_json(line) for line in lines if line.strip()]
        if not events or any(not isinstance(event, dict) for event in events):
            return failed('INVALID_OUTPUT')
        def kind(event):
            if 'type' in event and 'event' in event and event['type'] != event['event']:
                raise ValueError('contradictory discriminator')
            return event.get('type', event.get('event'))
        kinds = [kind(event) for event in events]
        if kinds.count('init') != 1 or kinds.count('result') != 1 or kinds[0] != 'init' or kinds[-1] != 'result':
            return failed('INVALID_OUTPUT')
        init, terminal = events[0].get('init'), events[-1].get('result')
        if not isinstance(init, dict) or not isinstance(terminal, dict):
            return failed('INVALID_OUTPUT')
        cwd = init.get('cwd')
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or Path(cwd).resolve() != Path(workspace).resolve():
            return failed('WORKSPACE_MISMATCH')
        initial_session = events[0].get('conversation_id')
        final_session = terminal.get('conversation_id')
        sessions = [initial_session, final_session]
        sessions += [value for value in (init.get('conversation_id'), events[-1].get('conversation_id'))
                     if value is not None]
        if (any(not isinstance(value, str) or not _ID.fullmatch(value) for value in sessions)
                or len(set(sessions)) != 1 or (conversation_id is not None and sessions[0] != conversation_id)):
            return failed('SESSION_MISMATCH')
        effective = init.get('model')
        terminal_model = terminal.get('model')
        if any(value is not None and value != model for value in (effective, terminal_model)):
            return failed('MODEL_MISMATCH')
        issue, tool_issues = _tool_issue(events[1:-1])
        if issue:
            if issue == 'NESTED_EXECUTION':
                response = terminal.get('response')
                if isinstance(response, str) and response.strip():
                    result['response'] = response[:_UNTRUSTED_RESPONSE_LIMIT]
                result['response_untrusted'] = True
                result['detail'] = {'rule': 'collab_tool'}
            return failed(issue)
        if capture.returncode != 0:
            return failed('CLI_FAILED')
        status = terminal.get('status')
        if status != 'SUCCESS':
            return failed('PERMISSION_DENIED' if status in {'DENIED', 'PERMISSION_DENIED'} else 'CLI_FAILED')
        response = terminal.get('response')
        if not isinstance(response, str) or not response.strip():
            return failed('MISSING_RESPONSE')
        result.update(status='SUCCESS', reason='SUCCESS', effective_model=effective or terminal_model,
                      conversation_id=sessions[0], response=response, tool_issues=tool_issues)
        return result
    except (UnicodeError, ValueError, OSError, TypeError, RecursionError):
        return failed('INVALID_OUTPUT')
