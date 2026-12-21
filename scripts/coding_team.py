# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "pywinpty==3.1.1; sys_platform == 'win32'",
#     "pyte==0.8.2; sys_platform == 'win32'",
# ]
# ///
"""Unified coding-team CLI for installation, chat controls, orchestration and external workers.
Every invocation prints exactly one JSON object.

Exit codes: 0 success or healthy; 1 valid but negative (doctor found problems,
`orchestrator status` cannot claim); 2 error (including install conflicts).
"""
from __future__ import annotations

import sys

# The installed copy must not leave scripts/__pycache__ behind (it would block uninstall).
sys.dont_write_bytecode = True

from pathlib import Path  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import argparse  # noqa: E402
import hashlib  # noqa: E402
import itertools  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import stat  # noqa: E402

import ct_cli_workers  # noqa: E402
import ct_install  # noqa: E402
import ct_orchestration  # noqa: E402
import ct_rules  # noqa: E402  (read-only marker parsing; writes go through ct_install)
from ct_platform import (PLATFORMS, chat_id_from_env, detect_platform, load_platform,  # noqa: E402
                         read_json_unique, resolve_tier, validate_platform)
from ct_roles import guarantees, load_roles, render_agent  # noqa: E402

SOURCE_ROOT = SCRIPT_DIR.parent
DESCRIPTION = 'Unified coding-team CLI; prints exactly one JSON object.'
SUPERPOWERS_SKILL = ('skills', 'subagent-driven-development', 'SKILL.md')
SEARCH_DEPTH = 12
_MODEL_LINE = re.compile(r'^model\s*[:=]\s*"?([^"\n]*?)"?\s*$')
_RETIRED_CONTROLS = {'on', 'off', 'on --global', 'off --global', 'reset'}


class CliError(Exception):
    """Argument error; reported as JSON instead of argparse's usage text."""

    def __init__(self, message, *, hint=None):
        super().__init__(message)
        self.hint = hint


class HelpRequested(Exception):
    """-h/--help: reported as one JSON object {"help": text} with exit 0."""

    def __init__(self, text):
        super().__init__('help requested')
        self.text = text


# argparse echoes a rejected choice value; a secret typed in the wrong place must not be.
_INVALID_CHOICE = re.compile(r"invalid choice: .*? \(choose from", re.S)


def _format_accepted(items):
    if len(items) == 1:
        return items[0]
    return ', '.join(items[:-1]) + ' and ' + items[-1]


def _usage_hint(parser, action):
    sub_action = next((item for item in parser._actions if isinstance(item, argparse._SubParsersAction)), None)
    if sub_action is None:
        return None
    if not action or action not in sub_action.choices:
        return 'accepted actions: ' + _format_accepted(list(sub_action.choices))
    subparser = sub_action.choices[action]
    accepted = []
    for item in subparser._actions:
        if isinstance(item, argparse._HelpAction):
            continue
        if item.option_strings:
            accepted.append(item.option_strings[-1])
        else:
            accepted.append(item.metavar or item.dest.upper())
    if not accepted:
        return f'{action} accepts no arguments'
    return f'{action} accepts {_format_accepted(accepted)} only'


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CliError(_INVALID_CHOICE.sub('invalid choice (choose from', message))

    def print_help(self, file=None):
        raise HelpRequested(self.format_help())

    def parse_args(self, args=None, namespace=None):
        parsed, extras = self.parse_known_args(args, namespace)
        if extras:
            # Never echo the values: a token or secret may have been typed in the wrong place.
            raise CliError('%d unrecognized argument(s) rejected; values are not shown' % len(extras),
                           hint=_usage_hint(self, getattr(parsed, 'action', None)))
        return parsed


# --- platform ------------------------------------------------------------------------------

def _manifest_platform(source_root=SOURCE_ROOT):
    try:
        data = json.loads((Path(source_root) / ct_install.MANIFEST_NAME).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    platform = data.get('platform') if isinstance(data, dict) else None
    return platform if platform in PLATFORMS else None


def resolve_platform(arg, env) -> str:
    """--platform, else this copy's install manifest, else unambiguous env detection."""
    if arg:
        return arg
    platform = _manifest_platform()
    if platform:
        return platform
    platform = detect_platform(env)
    if platform is None:
        raise ValueError('cannot determine platform; pass --platform')
    return platform


def _config(name):
    return load_platform(name, SOURCE_ROOT)


# --- doctor --------------------------------------------------------------------------------

def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _model_in_file(data, fmt):
    """The model line of a rendered agent's header, None if absent."""
    lines = data.decode('utf-8', errors='replace').splitlines()
    if fmt in ('claude-md', 'antigravity-md'):
        if not lines or lines[0].strip() != '---':
            return None
        header = []
        for line in lines[1:]:
            if line.strip() == '---':
                break
            header.append(line)
    else:  # codex-toml: top-level keys before the instructions
        header = []
        for line in lines:
            if line.startswith('developer_instructions'):
                break
            header.append(line)
    for line in header:
        match = _MODEL_LINE.match(line.strip())
        if match:
            return match.group(1) or None
    return None


def _is_link_entry(entry):
    """Symlink, junction or other reparse point (DirEntry.is_junction needs Python 3.12)."""
    if entry.is_symlink():
        return True
    attributes = getattr(entry.stat(follow_symlinks=False), 'st_file_attributes', 0)
    return bool(attributes & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0))


def _walk_dirs(directory, depth=0):
    """Yield real directories below directory, depth-limited, never through links."""
    if depth >= SEARCH_DEPTH:
        return
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    for entry in entries:
        try:
            if _is_link_entry(entry) or not entry.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue
        yield Path(entry.path)
        yield from _walk_dirs(entry.path, depth + 1)


def _find_superpowers(roots):
    """Any `**/skills/subagent-driven-development/SKILL.md` below the roots (links not followed)."""
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for directory in itertools.chain([root], _walk_dirs(root)):
            if (directory.name == SUPERPOWERS_SKILL[1] and directory.parent.name == SUPERPOWERS_SKILL[0]
                    and (directory / SUPERPOWERS_SKILL[2]).is_file()):
                return True
    return False


def _superpowers_enabled(cfg, config_root):
    if cfg['platform'] != 'claude-code':
        return None
    try:
        settings = json.loads((Path(config_root) / 'settings.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    plugins = settings.get('enabledPlugins') if isinstance(settings, dict) else None
    if not isinstance(plugins, dict):
        return None
    values = [value for key, value in plugins.items() if 'superpowers' in str(key).lower()]
    if not values:
        return None
    return any(value is True for value in values)


def _rules_status(paths):
    rules_file = paths['global_rules_file']
    if rules_file is None:
        return 'not_applicable'
    try:
        if ct_install._linked([rules_file], paths):
            return 'invalid'
        data = Path(rules_file).read_bytes()
    except FileNotFoundError:
        return 'absent'
    except OSError:
        return 'invalid'
    try:
        found = ct_rules._markers(data)
    except ValueError:
        return 'invalid'
    return 'present' if found else 'absent'


def _external_status(cfg, env, home):
    if not ct_cli_workers.providers_for(cfg['platform']):
        return {}
    try:
        return ct_cli_workers.status(cfg, env, home)
    except ct_cli_workers.CliWorkerError as error:
        return error.as_dict()


def doctor(cfg, *, scope, env, home, project_dir) -> dict:
    """Read-only health report of an installation. Never calls the runtime."""
    paths = ct_install._resolve_paths(cfg, scope, env, home, project_dir)
    config_root = paths['config_root']
    skill_dir = Path(paths['skill_dir'])
    report = {'platform': cfg['platform'], 'scope': scope,
              'manifest_path': (skill_dir / ct_install.MANIFEST_NAME).as_posix(), 'manifest_error': None}
    manifest = None
    try:
        manifest = ct_install._load_manifest(skill_dir)
        if manifest is None:
            report['manifest'] = 'missing'
        elif manifest['platform'] != cfg['platform'] or manifest['scope'] != scope:
            report['manifest'] = 'invalid'
            report['manifest_error'] = ('manifest belongs to a %s (%s scope) installation'
                                        % (manifest['platform'], manifest['scope']))
            manifest = None
        else:
            report['manifest'] = 'ok'
    except (OSError, ValueError) as error:
        report['manifest'], report['manifest_error'] = 'invalid', str(error)

    modified, missing = [], []
    managed = (manifest or {}).get('files', {})
    config_matches = False
    config_rel = f'platforms/{cfg["platform"]}.json'
    for label, entries in managed.items():
        for rel, digest in entries.items():
            path = Path(paths[label]) / rel
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                missing.append(path.as_posix())
                continue
            except OSError:
                modified.append(path.as_posix())
                continue
            if _sha(data) != digest:
                modified.append(path.as_posix())
            elif label == 'skill_dir' and rel == config_rel:
                try:
                    config_matches = json.loads(data.decode('utf-8-sig')) == cfg
                except ValueError:
                    pass
    report['modified_files'], report['missing_files'] = sorted(modified), sorted(missing)
    report['journal_present'] = Path(paths['journal_file']).exists()

    options = (manifest or {}).get('options') or {}
    docs_mcp = options.get('docs_mcp') if isinstance(options, dict) else None
    mcp_tools = {'docs_lookup': list(docs_mcp)} if isinstance(docs_mcp, list) and docs_mcp else None
    roles = load_roles(SOURCE_ROOT / 'agents' / 'roles')
    agents = {}
    for role_id, role in roles.items():
        for variant_id, caps in role['variants'].items():
            rel, expected = render_agent(role_id, variant_id, roles, cfg, mcp_tools)
            path = Path(paths['agents_dir']) / rel
            try:
                data = path.read_bytes()
            except OSError:
                data = None
            evidence_matches = (config_matches and data == expected
                                and _sha(data) == managed.get('agents_dir', {}).get(rel))
            role_guarantees = guarantees(caps, cfg, mcp_tools)
            if not evidence_matches:
                role_guarantees = dict.fromkeys(role_guarantees, 'unverified')
            agents[variant_id] = {
                'present': data is not None,
                'requested_tier': resolve_tier(cfg, role_id)['tier'],
                'model_in_file': None if data is None else _model_in_file(data, cfg['agent_format']),
                'guarantees': role_guarantees,
            }
    report['agents'] = agents
    report['model_availability'] = 'unverified'
    report['force_model_env_active'] = [key for key in cfg['force_model_env']
                                        if isinstance(env.get(key), str) and env[key].strip()]

    report['rules_block'] = _rules_status(paths)
    report['superpowers'] = {
        'installed': 'found' if _find_superpowers([config_root, Path(home) / '.agents' / 'skills'])
        else 'not_found',
        'enabled': _superpowers_enabled(cfg, config_root),
        'available_in_session': 'determined by Leader at runtime',
    }

    problems = []
    if report['manifest'] != 'ok':
        problems.append('manifest ' + report['manifest'])
    if modified:
        problems.append('managed files were modified')
    if missing:
        problems.append('managed files are missing')
    if report['journal_present']:
        problems.append('an install/uninstall did not finish; run `install --recover`')
    if not all(agent['present'] for agent in agents.values()):
        problems.append('agent files are missing')
    if (report['manifest'] == 'ok'
            and any(agent['present'] and 'unverified' in agent['guarantees'].values()
                    for agent in agents.values())):
        problems.append('agent files do not match the expected render')
    if report['rules_block'] == 'present':
        problems.append('legacy global rules block is present; run a user-scope install to remove it')
    if report['rules_block'] == 'invalid':
        problems.append('legacy global rules file could not be inspected safely')
    report['problems'] = problems
    report['healthy'] = not problems
    if ct_cli_workers.providers_for(cfg['platform']):
        report['external_workers'] = _external_status(cfg, env, home)
    return report


# --- argument parsing ----------------------------------------------------------------------

def _parser():
    parser = _Parser(prog='coding_team.py', description=DESCRIPTION)
    sub = parser.add_subparsers(dest='action', required=True, parser_class=_Parser)

    def scoped(item):
        item.add_argument('--scope', choices=('user', 'project'), default='user')
        item.add_argument('--project-dir', type=Path)

    item = sub.add_parser('install')
    item.add_argument('--platform', choices=PLATFORMS, required=True)
    scoped(item)
    item.add_argument('--docs-mcp', action='append', default=[], metavar='NAME')
    item.add_argument('--dry-run', action='store_true')
    item.add_argument('--replace-unmanaged', action='store_true')
    item.add_argument('--overwrite-modified', action='store_true')
    item.add_argument('--recover', action='store_true')

    item = sub.add_parser('uninstall')
    item.add_argument('--platform', choices=PLATFORMS, required=True)
    scoped(item)
    item.add_argument('--dry-run', action='store_true')
    item.add_argument('--remove-modified', action='store_true')

    for name in ('status', 'command'):
        item = sub.add_parser(name)
        if name == 'command':
            item.add_argument('text')
            item.add_argument('--dot-selection', nargs=3, metavar=('TOKEN', 'MODEL_NUMBER', 'EFFORT_NUMBER'))
            item.add_argument('--dot-handoff-run', metavar='RUN_ID')
        item.add_argument('--platform', choices=PLATFORMS)

    item = sub.add_parser('external')
    item.add_argument('operation', choices=('inspect', 'run', 'reconcile', 'ack'))
    item.add_argument('provider', choices=ct_cli_workers.PROVIDERS)
    item.add_argument('--platform', choices=PLATFORMS)

    item = sub.add_parser('doctor')
    item.add_argument('--platform', choices=PLATFORMS)
    scoped(item)

    item = sub.add_parser('check-config')
    item.add_argument('--platform', choices=PLATFORMS)
    item.add_argument('--input', type=Path)

    item = sub.add_parser('orchestrator')
    item.add_argument('operation', choices=('status', 'claim', 'takeover', 'handoff', 'release', 'route'))
    item.add_argument('--platform', choices=PLATFORMS)
    item.add_argument('--workspace', type=Path)
    item.add_argument('--task-id')
    item.add_argument('--mode')
    item.add_argument('--phase')
    item.add_argument('--input', type=Path)
    item.add_argument('--session-id')
    item.add_argument('--token')
    item.add_argument('--reason')
    item.add_argument('--user-confirmed', action='store_true')
    return parser


# --- subcommands ---------------------------------------------------------------------------

def _context(args, env, home):
    project_dir = None if args.project_dir is None else Path(os.path.abspath(args.project_dir))
    return dict(scope=args.scope, env=env, home=home, project_dir=project_dir)


def _install(args, env, home):
    cfg = _config(args.platform)
    if args.recover:
        extra = [flag for flag, value in (('--dry-run', args.dry_run), ('--docs-mcp', args.docs_mcp),
                                           ('--replace-unmanaged', args.replace_unmanaged),
                                           ('--overwrite-modified', args.overwrite_modified)) if value]
        if extra:
            raise CliError('--recover performs a real recovery and cannot be combined with '
                           + ', '.join(extra) + '; only --platform, --scope and --project-dir apply')
        result = ct_install.recover(cfg, **_context(args, env, home))
        return dict(result, platform=cfg['platform']), 0
    plan = ct_install.build_plan(SOURCE_ROOT, cfg, docs_mcp=args.docs_mcp, **_context(args, env, home))
    result = ct_install.apply_plan(plan, dry_run=args.dry_run, replace_unmanaged=args.replace_unmanaged,
                                   overwrite_modified=args.overwrite_modified)
    return dict(result, platform=cfg['platform'], scope=args.scope), 0


def _uninstall(args, env, home):
    cfg = _config(args.platform)
    result = ct_install.uninstall(cfg, dry_run=args.dry_run, remove_modified=args.remove_modified,
                                  **_context(args, env, home))
    return dict(result, platform=cfg['platform'], scope=args.scope), 0


def _controls(args, env, home):
    cfg = _config(resolve_platform(args.platform, env))
    action = 'status'
    if args.action == 'command':
        text = args.text.strip()
        text = ct_cli_workers.normalize_command(text)
        external = ct_cli_workers.parse_command(text)
        if args.dot_selection is not None and external != ('dot', 'agent'):
            raise ct_cli_workers.CliWorkerError('INVALID_DOT_SELECTION')
        if args.dot_handoff_run is not None and external not in (('dot', 'on'), ('dot', 'agent'), ('all', 'on')):
            raise ct_cli_workers.CliWorkerError('INVALID_DOT_HANDOFF')
        if external is not None:
            provider, worker_action = external
            if provider == 'all':
                result = ct_cli_workers.control_all(cfg, env, home, worker_action, handoff_run=args.dot_handoff_run)
                code = 0 if result.get('ok') is True else (1 if result.get('reason') == 'NO_CLI_WORKERS' else 2)
                return result, code
            return ct_cli_workers.control(cfg, env, home, provider, worker_action,
                                          dot_selection=args.dot_selection, handoff_run=args.dot_handoff_run), 0
        words = text.lower().split()
        action = ''
        if words and words[0] in ct_cli_workers.COMMAND_PREFIXES and '\n' not in text and '\r' not in text:
            action = ' '.join(words[1:])
        if action in _RETIRED_CONTROLS:
            return {'reason': 'CONTROL_REMOVED',
                    'hint': "Enable or disable Coding Team in the app's skill settings."}, 2
        if action == 'help':
            help_lines = ['/coding-team status - show worker settings and agent role capabilities for this chat',
                          '/coding-team help - show the available commands']
            help_lines.extend(ct_cli_workers.help_lines(cfg['platform']))
            return {'help': help_lines}, 0
        if action != 'status':
            return {'reason': 'UNKNOWN_COMMAND', 'hint': 'Use /coding-team help.'}, 2
    roles = load_roles(SOURCE_ROOT / 'agents' / 'roles')
    agent_roles = {
        variant: {'description': role['description'], 'capabilities': capabilities}
        for role in roles.values()
        for variant, capabilities in role['variants'].items()
    }
    return {'platform': cfg['platform'], 'chat_id': chat_id_from_env(cfg, env) or 'UNKNOWN',
            'external_workers': _external_status(cfg, env, home), 'agent_roles': agent_roles}, 0


def _external(args, env, home):
    cfg = _config(resolve_platform(args.platform, env))
    if args.operation == 'reconcile' and args.provider != 'dot':
        raise ct_cli_workers.CliWorkerError('INVALID_OPERATION')
    payload = {}
    if args.operation != 'inspect':
        limit = 256 * 1024
        stdin_detail = {'constraint': 'one UTF-8 JSON object up to 256 KiB on stdin'}
        raw = sys.stdin.buffer.read(limit + 1)
        if len(raw) > limit:
            raise ct_cli_workers.CliWorkerError('INVALID_PAYLOAD', detail=stdin_detail)
        try:
            payload = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_fields)
        except (UnicodeError, ValueError, RecursionError):
            raise ct_cli_workers.CliWorkerError('INVALID_PAYLOAD', detail=stdin_detail) from None
        if not isinstance(payload, dict):
            raise ct_cli_workers.CliWorkerError('INVALID_PAYLOAD', detail=stdin_detail)
    result = ct_cli_workers.execute(cfg, env, home, args.provider, args.operation, payload, SOURCE_ROOT)
    failed = result.get('ok') is False or result.get('status') in ('ERROR', 'UNKNOWN')
    return result, (1 if failed else 0)


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate payload field')
        result[key] = value
    return result


def _doctor(args, env, home):
    cfg = _config(resolve_platform(args.platform, env))
    report = doctor(cfg, **_context(args, env, home))
    return report, 0 if report['healthy'] else 1


def _check_config(args, env, home):
    if args.input is not None:
        data = read_json_unique(args.input)
        if not isinstance(data, dict):
            raise ValueError('platform config must be an object')
        result = validate_platform(data)
        if args.platform and data['platform'] != args.platform:
            raise ValueError('platform %r does not match requested %r' % (data['platform'], args.platform))
        return dict(result, input=Path(args.input).as_posix()), 0
    name = resolve_platform(args.platform, env)
    load_platform(name, SOURCE_ROOT)
    return {'valid': True, 'platform': name, 'availability_verified': False}, 0


def _session_id(args, env):
    if args.session_id is not None:
        return args.session_id
    try:
        name = resolve_platform(args.platform, env)
    except ValueError:
        return None  # no platform, no trusted session id: never guess
    return chat_id_from_env(_config(name), env)


def _orchestrator(args, env, home):
    op = args.operation
    if op == 'route':
        if args.input is None:
            raise CliError('orchestrator route requires --input FACTS.json')
        return ct_orchestration.route(read_json_unique(args.input)), 0
    workspace = Path(args.workspace) if args.workspace is not None else Path.cwd()
    if not workspace.is_dir():
        raise ValueError('workspace does not exist or is not a directory: ' + workspace.as_posix())
    workspace = workspace.resolve()

    def need(*names):
        missing = ['--' + name.replace('_', '-') for name in names if not getattr(args, name)]
        if missing:
            raise CliError('orchestrator %s requires %s' % (op, ', '.join(missing)))

    if op == 'status':
        result = ct_orchestration.status(workspace, args.task_id)
        return result, 0 if result['can_claim'] else 1
    session_id = _session_id(args, env)
    if op == 'claim':
        need('task_id', 'mode', 'phase')
        return ct_orchestration.claim(workspace, args.task_id, args.mode, args.phase,
                                      session_id=session_id, token=args.token), 0
    if op == 'takeover':
        need('task_id', 'reason')
        return ct_orchestration.takeover(workspace, args.task_id, session_id=session_id, reason=args.reason,
                                         user_confirmed=args.user_confirmed), 0
    if op == 'handoff':
        need('input')
        record = read_json_unique(args.input)
        if not isinstance(record, dict):
            raise ValueError('handoff record must be an object')
        if args.user_confirmed:
            record['user_confirmed'] = True
        if args.token is not None:
            record['token'] = args.token
        return ct_orchestration.handoff(workspace, record, session_id=session_id), 0
    need('task_id')
    return ct_orchestration.release(workspace, args.task_id, session_id=session_id, token=args.token), 0


HANDLERS = {'install': _install, 'uninstall': _uninstall, 'status': _controls, 'command': _controls,
            'doctor': _doctor, 'check-config': _check_config, 'orchestrator': _orchestrator,
            'external': _external}


def _error(error, action):
    if isinstance(error, ct_cli_workers.CliWorkerError):
        return error.as_dict()
    hint = getattr(error, 'hint', None)
    if action == 'external':
        result: dict[str, object] = {'ok': False, 'reason': 'EXTERNAL_COMMAND_FAILED'}
        if hint:
            result['hint'] = hint
        return result
    result = {'error': str(error), 'error_type': type(error).__name__}
    if hint:
        result['hint'] = hint
    paths = getattr(error, 'paths', None)
    if paths:
        result['paths'] = list(paths)
    if isinstance(error, ct_orchestration.OrchestrationConflict):
        result['blockers'] = error.blockers
    if isinstance(error, ct_install.InstallRolledBack):
        result['backup_dir'] = error.backup_dir
    if action == 'check-config':
        result.update(valid=False, availability_verified=False)
    return result


def main(argv=None) -> int:
    env = dict(os.environ)
    argv = sys.argv[1:] if argv is None else list(argv)
    # Keep command-specific exception output even when argument parsing fails.
    action = argv[0] if argv and argv[0] in HANDLERS else None
    try:
        args = _parser().parse_args(argv)
        action = args.action
        result, code = HANDLERS[action](args, env, Path.home())
    except HelpRequested as request:
        result, code = {'help': request.text}, 0
    except Exception as error:  # every outcome is reported as one JSON object
        result, code = _error(error, action), 2
    print(json.dumps(result, default=str))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
