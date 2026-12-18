"""Official Codex CLI adapter (``codex exec --json``). Provider wire data stays outside the shared store.

Verified against codex-cli 0.171.0-alpha on Windows. The user's config.toml is not loaded; only its
Windows sandbox mode is copied. Every turn pins the sandbox, disables approvals and turns off the
features that can start other agents or reach outside the sandbox.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import re
import shlex
import tomllib

import ct_cli_process as process
from ct_agy_cli import AdapterError, _inside, _json

_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,159}\Z')
# Codex adds effort levels over time; the model catalog says which a model has. Only the shape is
# fixed here, because the value is written into a -c override.
_EFFORT = re.compile(r'[a-z][a-z0-9_-]{0,31}\Z')
_PROBE_TIMEOUT = 60
# The alpha CLI still exposes collaboration.spawn_agent with these off; decode() fails such turns.
_DISABLED_FEATURES = ('multi_agent', 'multi_agent_v2', 'apps', 'hooks', 'memories', 'plugins', 'image_generation',
                      'browser_use', 'browser_use_external', 'computer_use', 'in_app_browser', 'goals',
                      'skill_search')
# Defense in depth only (ADVISORY): credential stores a worker must not read, and encoded PowerShell
# that would hide the command. Skills under ~/.agents or ~/.codex/skills stay readable.
_PROTECTED_READ = re.compile(
    r'(?<![A-Za-z0-9_-])\.(?:ssh|aws|gnupg|kube|netrc|git-credentials)(?![A-Za-z0-9_-])'
    r'|\.netrc\b|\.git-credentials\b'
    r'|[\\/]\.config[\\/]gcloud\b|\bauth\.json\b|\.credentials\.json\b|\boauth_creds\.json\b',
    re.IGNORECASE)
_BASE64_DECODE = re.compile(r'FromBase64String', re.IGNORECASE)
_WINDOWS_SANDBOXES = ('elevated', 'unelevated')
_MAX_CONFIG = 1_048_576
_CLI_ENVIRONMENT = {
    'APPDATA', 'CODEX_HOME', 'COMMONPROGRAMFILES', 'COMPUTERNAME', 'COMSPEC', 'HOME', 'HOMEDRIVE',
    'HOMEPATH', 'LOCALAPPDATA', 'NUMBER_OF_PROCESSORS', 'OS', 'PATH', 'PATHEXT', 'PROCESSOR_ARCHITECTURE',
    'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'SYSTEMDRIVE', 'SYSTEMROOT', 'TEMP', 'TMP',
    'USERDOMAIN', 'USERNAME', 'USERPROFILE', 'WINDIR',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
}
_PROXY_URLS = {'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'}
# A worker command that would start another agent or AI CLI session.
# Fail closed: a worker CLI token anywhere in a shell segment counts as a launch, unless the segment's
# program is a known read-only search/read tool (so `rg "agy"` in a repository about these CLIs is fine).
# Shell wrappers (powershell -Command, cmd /c, bash -c ...) are unwrapped and checked again.
_WORKER_TOKEN = re.compile(
    r'(?<![\w.-])(?:agy(?:\.exe)?(?![\w.-])|codex(?:\.exe)?["\']?\s+(?:exec|e|resume)\b'
    r'|claude(?:\.exe)?["\']?\s+(?:-p|--print)\b)|coding_team\.py\b.*\bexternal\b', re.IGNORECASE)
_SHELLS = {'powershell', 'pwsh', 'cmd', 'bash', 'sh', 'zsh'}
_SHELL_FLAGS = {'-c', '-command', '/c', '/k'}
_READ_ONLY_PROGRAMS = {'rg', 'grep', 'findstr', 'select-string', 'sls', 'get-content', 'gc', 'cat', 'type',
                       'more', 'head', 'tail', 'get-childitem', 'ls', 'dir', 'select-object', 'measure-object',
                       'sort-object', 'wc'}
_READ_ONLY_GIT = {'log', 'grep', 'diff', 'show', 'status', 'blame', 'ls-files'}
# graphify graph lookups only read graphify-out; their free-text question may name a worker.
_GRAPHIFY_PROGRAMS = {'graphify', 'graphify.exe'}
_READ_ONLY_GRAPHIFY = {'query', 'path', 'explain'}
_SAFE_GRAPHIFY_OPTION = re.compile(r'--(?:budget|dfs|bfs|graph|depth)(?:=[^\r\n]*)?')
# Positive allowlist: a read-only tool keeps its exemption only when every option is known safe.
# Short clusters may not contain O (git grep -O pager), o or z; long options must be listed exactly
# (no abbreviations), so exec-capable ones such as rg --pre/--hostname-bin or git --ext-diff never pass.
_SAFE_GIT_SHORT = re.compile(r'-[A-NP-Za-bd-np-y0-9]+')  # git: also no c (global -c config)
_SAFE_OPTION = re.compile(
    r'-[A-NP-Za-np-y0-9]+|--|--(?:line-number|ignore-case|smart-case|case-sensitive|fixed-strings|'
    r'files-with-matches|files|count|word-regexp|line-regexp|hidden|no-ignore|max-count|max-depth|context|'
    r'before-context|after-context|glob|iglob|type|type-not|heading|no-heading|json|vimgrep|null|'
    r'invert-match|extended-regexp|perl-regexp|recursive|oneline|stat|shortstat|name-only|name-status|cached|'
    r'staged|format|pretty|follow|all|graph|decorate|no-color|color|untracked-files|porcelain|short|'
    r'branch|abbrev-commit|reverse|since|until|author|grep)(?:=\S*)?')


def _tokens(segment):
    """Quote-aware words (backslashes kept for Windows paths); None when quoting is unbalanced."""
    lexer = shlex.shlex(segment, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ''
    try:
        return list(lexer)
    except ValueError:
        return None


def _segments(command):
    """Split on shell separators outside single quotes (literal in PowerShell and POSIX shells).
    Double-quoted text can interpolate, so separators inside it still split (conservative)."""
    command = re.sub(r'[\r\v\f\x85  ]', '\n', command)  # every line terminator separates
    if re.search(r'\\[\'"]', command):
        return re.split(r'[;&|\n(){}`]', command)  # escaped quotes: no quote tracking at all
    parts, current, single, double = [], [], False, False
    for char in command:
        if char == "'" and not double:
            single = not single
        elif char == '"' and not single:
            double = not double
        if not single and char in ';&|\n(){}`':
            parts.append(''.join(current))
            current = []
        else:
            current.append(char)
    parts.append(''.join(current))
    return parts


def _options_safe(tokens, git):
    for token in tokens[1:]:
        if not token.startswith('-'):
            continue
        if git and token.startswith('-') and not token.startswith('--'):
            if not _SAFE_GIT_SHORT.fullmatch(token):
                return False
        elif not _SAFE_OPTION.fullmatch(token):
            return False
    return True


def _graphify_options_safe(tokens):
    return all(_SAFE_GRAPHIFY_OPTION.fullmatch(token) for token in tokens[2:] if token.startswith('-'))


def _program(word):
    name = re.split(r'[\\/]', word.strip('"\''))[-1].lower()
    return name[:-4] if name.endswith('.exe') else name


# Code mode sends JavaScript such as tools.exec_command({cmd:'rg -n "agy" x'}); check each cmd string.
_CODE_MODE_CMD = re.compile(r'\bcmd\s*:\s*([\'"`])((?:\\.|(?!\1).)*)\1', re.DOTALL)
# A literal patch only edits files; its text (code that may name a worker) is not a command.
_CODE_MODE_PATCH = re.compile(r'\btools\.apply_patch\(\s*([\'"`])(?:\\.|(?!\1).)*\1\s*\)', re.DOTALL)
_JS_ESCAPES = {'n': '\n', 'r': '\r', 't': '\t', '\\': '\\', "'": "'", '"': '"', '`': '`', '$': '$'}


def _js_unescape(text):
    """Decode the simple escapes; None (fail closed) for \\x, \\u, line continuations and the rest."""
    if any(escape not in _JS_ESCAPES for escape in re.findall(r'\\(.)', text, flags=re.DOTALL)):
        return None
    return re.sub(r'\\(.)', lambda match: _JS_ESCAPES[match.group(1)], text, flags=re.DOTALL)


def _strip_patch(match):
    # A template literal can interpolate code, so it keeps the full check.
    return match.group(0) if match.group(1) == '`' and '${' in match.group(0) else 'tools.apply_patch("")'


_PS_PROGRAMS = {'powershell', 'pwsh'}
_UNWRAP_SHELLS = {'cmd', 'bash', 'sh', 'zsh'}
_PS_OPT_SHAPE = re.compile(r'^([A-Za-z]+)(?:[:=](.*))?$', re.DOTALL)
_PS_FALLBACK_OPT = re.compile(r'(?:^|\s)[-/]([A-Za-z]+)(?=$|\s|[:="\'])')


def _ps_is_encoded_opt(name):
    return bool(name) and (name in ('e', 'ec', 'ea')
                           or 'encodedcommand'.startswith(name)
                           or 'encodedarguments'.startswith(name))


def _ps_is_command_opt(name):
    return name == 'c' or (len(name) >= 2 and 'command'.startswith(name))


def _ps_is_file_opt(name):
    return bool(name) and 'file'.startswith(name)


def _ps_takes_value_opt(name):
    return (name in ('ep', 'if', 'o', 'of', 'wd')
            or (len(name) >= 2 and 'executionpolicy'.startswith(name))
            or (bool(name) and 'windowstyle'.startswith(name))
            or (bool(name) and 'version'.startswith(name))
            or (len(name) >= 4 and 'configurationname'.startswith(name))
            or (len(name) >= 3 and 'inputformat'.startswith(name))
            or (len(name) >= 2 and 'outputformat'.startswith(name))
            or (len(name) >= 2 and 'workingdirectory'.startswith(name))
            or (len(name) >= 2 and 'psconsolefile'.startswith(name))
            or (len(name) >= 2 and 'custompipename'.startswith(name))
            or (len(name) >= 2 and 'settingsfile'.startswith(name)))


def _ps_fallback(tail):
    for match in _PS_FALLBACK_OPT.finditer(tail):
        opt = match.group(1).lower()
        if _ps_is_command_opt(opt) or _ps_is_file_opt(opt):
            return False
        if _ps_is_encoded_opt(opt):
            return True
    return False


_PS_WORD = re.compile(r'(?<![\w.-])(?:powershell|pwsh)(?:\.exe)?(?![\w.-])', re.IGNORECASE)
_PS_ANYWHERE = re.compile(r'(?:powershell|pwsh)(?:\.exe)?(?![\w.-])', re.IGNORECASE)  # also /cpowershell
_SHELL_RUN_FLAG = re.compile(r'(?:-[a-z]*c|/c|/k|-command)', re.IGNORECASE)  # -c, -lc, -ec, /c ...


def _ps_walk(tokens, start, depth):
    """Walk powershell's own options from tokens[start] (the program word)."""
    i = start + 1
    while i < len(tokens):
        token = tokens[i]
        if len(token) < 2 or token[0] not in '-/' or not token[1].isalpha():
            inner = token if len(tokens) == i + 1 else shlex.join(tokens[i:])
            return _encoded_powershell(inner, depth + 1)
        match = _PS_OPT_SHAPE.match(token[1:])
        if not match:
            # A quoted option list such as Start-Process -ArgumentList '-enc X': read its options too.
            inner = _tokens(token)
            if inner and _ps_walk(['powershell', *inner], 0, depth + 1):
                return True
            i += 1
            continue
        name, inline_val = match.group(1).lower(), match.group(2)
        if _ps_is_encoded_opt(name):
            return True
        if _ps_is_command_opt(name):
            parts = []
            if inline_val is not None:
                parts.append(inline_val)
            if i + 1 < len(tokens):
                parts.append(tokens[i + 1] if len(tokens) == i + 2 and not parts else shlex.join(tokens[i + 1:]))
            inner = ' '.join(parts)
            return bool(inner) and _encoded_powershell(inner, depth + 1)
        if _ps_is_file_opt(name):
            return False
        if _ps_takes_value_opt(name):
            i += 1 if inline_val is not None else 2
            continue
        i += 1
    return False


def _encoded_powershell_segments(command, depth):
    for segment in _segments(command):
        tokens = _tokens(segment)
        if tokens is None:
            # Unparsable: check the options after every powershell word (fail closed on an encoded one).
            if any(_ps_fallback(segment[match.end():]) for match in _PS_WORD.finditer(segment)):
                return True
            flag_match = re.search(r'(?:^|\s)(?:-[a-z]*c|/c|/k)(?=$|\s)', segment, re.IGNORECASE)
            if flag_match and _program(segment.split(None, 1)[0]) in _UNWRAP_SHELLS:
                inner = segment[flag_match.end():].strip()
                if len(inner) >= 2 and inner[0] in '"\'' and inner[-1] == inner[0]:
                    inner = inner[1:-1]
                if _encoded_powershell(inner, depth + 1):
                    return True
            continue
        for index, token in enumerate(tokens):
            program = _program(token)
            # Any position: env/nohup/start/Start-Process/xargs can launch powershell indirectly.
            if program in _PS_PROGRAMS and _ps_walk(tokens, index, depth):
                return True
            if program in _UNWRAP_SHELLS:
                flag = next((i for i, item in enumerate(tokens[index + 1:], index + 1)
                             if _SHELL_RUN_FLAG.fullmatch(item)), None)
                if flag is not None and flag + 1 < len(tokens):
                    inner = tokens[flag + 1] if len(tokens) == flag + 2 else shlex.join(tokens[flag + 1:])
                    if _encoded_powershell(inner, depth + 1):
                        return True
        # Fail closed for launchers the walk does not model (cmd /cpowershell, cmd /r, dash -c, ...):
        # outside read-only search tools, check the options after every powershell word in the text.
        first = _program(tokens[0]) if tokens else ''
        searching = (first in _READ_ONLY_PROGRAMS and _options_safe(tokens, git=False)) or (
            first == 'git' and len(tokens) > 1 and tokens[1].lower() in _READ_ONLY_GIT
            and _options_safe(tokens, git=True))
        # Drop cmd carets and quotes so p^ower"shell" -"enc" reads as powershell -enc.
        plain = re.sub(r'[\^"\'`]', '', segment)
        if not searching and any(_ps_fallback(plain[match.end():]) for match in _PS_ANYWHERE.finditer(plain)):
            return True
    return False


def _encoded_powershell(command, depth=0):
    if depth > 4:
        return True
    if 'tools.apply_patch' in command:
        command = _CODE_MODE_PATCH.sub(_strip_patch, command)
    if 'tools.exec_command' in command:
        commands = [_js_unescape(match.group(2)) for match in _CODE_MODE_CMD.finditer(command)]
        if any(inner is None for inner in commands):
            return True
        rest = _CODE_MODE_CMD.sub('cmd:""', command)
        return any(_encoded_powershell(inner, depth + 1) for inner in commands) or _encoded_powershell_segments(rest, depth)
    return _encoded_powershell_segments(command, depth)


def _protected_read_rule(command):
    if _PROTECTED_READ.search(command):
        return 'credential_path'
    if _encoded_powershell(command):
        return 'encoded_powershell'
    if _BASE64_DECODE.search(command):
        return 'base64_decode'
    return None


def _launches_worker(command, depth=0):
    if depth > 4:
        return True
    if 'tools.apply_patch' in command:
        command = _CODE_MODE_PATCH.sub(_strip_patch, command)
    if 'tools.exec_command' in command:
        commands = [_js_unescape(match.group(2)) for match in _CODE_MODE_CMD.finditer(command)]
        if any(inner is None for inner in commands):
            return True
        rest = _CODE_MODE_CMD.sub('cmd:""', command)
        return any(_launches_worker(inner, depth + 1) for inner in commands) or bool(_WORKER_TOKEN.search(rest))
    for segment in _segments(command):
        words = segment.split()
        if not words:
            continue
        program = _program(words[0])
        if program in _SHELLS:
            flag = next((i for i, word in enumerate(words[1:], 1) if word.lower() in _SHELL_FLAGS), None)
            if flag is not None:
                inner = segment.split(words[flag], 1)[1].strip()
                if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in '"\'':
                    inner = inner[1:-1]
                if _launches_worker(inner, depth + 1):
                    return True
                continue
        # An allowlisted tool stays read-only only when every option it gets is known safe.
        tokens = _tokens(segment)
        if tokens and program in _READ_ONLY_PROGRAMS and _options_safe(tokens, git=False):
            continue
        if (tokens and program == 'git' and len(tokens) > 1 and tokens[1].lower() in _READ_ONLY_GIT
                and _options_safe(tokens, git=True)):
            continue
        if (tokens and words[0].lower() in _GRAPHIFY_PROGRAMS and len(tokens) > 1
                and tokens[1].lower() in _READ_ONLY_GRAPHIFY and _graphify_options_safe(tokens)):
            continue
        if _WORKER_TOKEN.search(segment):
            return True
    return False


_NESTED_ITEMS = {'collab_tool_call', 'spawn_agent', 'subagent', 'agent_spawn'}
_UNTRUSTED_RESPONSE_LIMIT = 1024 * 1024
_KEEP_EVENT_TYPES = frozenset({'thread.started', 'turn.completed', 'turn.failed', 'error'})
_ITEM_EVENT_TYPES = frozenset({'item.completed', 'item.started', 'item.updated'})


def _keep_event(event):
    kind = event.get('type')
    if not isinstance(kind, str):
        return False
    if kind in _KEEP_EVENT_TYPES:
        return True
    if kind in _ITEM_EVENT_TYPES:
        item = event.get('item')
        return isinstance(item, dict) and item.get('type') == 'agent_message'
    return False


def _compact_stdout_line(line):
    return process.compact_json_line(line, _keep_event)


def _executable_ok(candidate, workspace):
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if (_inside(candidate.absolute(), workspace) or _inside(resolved, workspace) or not resolved.is_file()
            or (os.name != 'nt' and not os.access(resolved, os.X_OK))):
        return None
    return resolved


def _codex_sandbox_bin(env):
    configured = env.get('CODEX_HOME')
    if not isinstance(configured, str):
        return None
    configured = configured.strip().strip('"')
    if not configured or not Path(configured).is_absolute():
        return None
    try:
        return str((Path(configured) / '.sandbox-bin').resolve()).casefold()
    except (OSError, RuntimeError):
        return None


def _is_sandbox_stub(directory, sandbox_bin=None):
    path = Path(directory)
    parts = [part.casefold() for part in path.parts]
    if any(part == '.sandbox-bin' and '.codex' in parts[:index] for index, part in enumerate(parts)):
        return True
    if sandbox_bin is not None:
        try:
            if str(path.resolve()).casefold() == sandbox_bin:
                return True
        except (OSError, RuntimeError):
            pass
    return False


def find_executable(workspace, env, home):
    """A real codex executable on PATH, else the newest complete Codex app bundle."""
    workspace = Path(workspace).resolve(strict=True)
    sandbox_bin = _codex_sandbox_bin(env)
    name = 'codex.exe' if os.name == 'nt' else 'codex'
    for value in env.get('PATH', '').split(os.pathsep):
        value = value.strip().strip('"')
        if value and Path(value).is_absolute():
            directory = Path(value)
            if _is_sandbox_stub(directory, sandbox_bin):
                continue
            found = _executable_ok(directory / name, workspace)
            if found is not None and not _is_sandbox_stub(found.parent, sandbox_bin):
                return found
    local = env.get('LOCALAPPDATA')
    if os.name == 'nt' and local and Path(local).is_absolute():
        bundles = []
        try:
            folders = list((Path(local) / 'OpenAI' / 'Codex' / 'bin').iterdir())
        except OSError:
            folders = []
        for folder in folders:
            if not (folder / 'codex-code-mode-host.exe').is_file():
                continue
            found = _executable_ok(folder / name, workspace)
            if found is not None:
                bundles.append((found.stat().st_mtime, found))
        if bundles:
            return max(bundles)[1]
    raise AdapterError('CLI_NOT_FOUND')


def _child_environment(workspace, env):
    """Local paths and routing for the official CLI, never the Leader's session variables."""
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


def _probe(executable, workspace, env, argv):
    capture = process.start(_invocation(executable, workspace, env, argv)).wait(_PROBE_TIMEOUT)
    if (capture.reason != 'EXITED' or capture.returncode != 0 or not capture.stopped
            or len(capture.stdout) > process.STDOUT_LIMIT):
        raise AdapterError('PROBE_FAILED')
    return capture.stdout.decode('utf-8', errors='strict')


def inspect(executable, workspace, env):
    try:
        catalog = _json(_probe(executable, workspace, env, ('debug', 'models')))
        entries = catalog['models']
        if not isinstance(entries, list) or len(entries) > 1000:
            raise ValueError('invalid catalog')
        models, seen = [], set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError('invalid model')
            slug = entry.get('slug')
            if not isinstance(slug, str) or not _ID.fullmatch(slug) or slug in seen:
                raise ValueError('invalid slug')
            seen.add(slug)
            if entry.get('visibility') == 'hide':
                continue
            label = entry.get('display_name') or slug
            levels = entry.get('supported_reasoning_levels') or []
            efforts = [level.get('effort') if isinstance(level, dict) else level for level in levels]
            if (not isinstance(label, str) or len(label) > 500 or not isinstance(levels, list)
                    or any(not isinstance(value, str) or not _EFFORT.match(value) for value in efforts)):
                raise ValueError('invalid model fields')
            default = entry.get('default_reasoning_level')
            models.append({'id': slug, 'label': label, 'efforts': efforts,
                           'default_effort': default if default in efforts else None,
                           'quota_group': None, 'remaining_fraction': None})
        if not models:
            raise ValueError('empty catalog')
    except process.ProcessError as exc:
        if exc.reason == 'UNSUPPORTED_PLATFORM':
            raise AdapterError('UNSUPPORTED_PLATFORM') from None
        raise AdapterError('MODELS_UNAVAILABLE') from None
    except (AdapterError, UnicodeError, ValueError, KeyError, TypeError):
        raise AdapterError('MODELS_UNAVAILABLE') from None
    return {'models': models, 'quota_groups': [], 'quota_status': 'UNKNOWN',
            'permission_guarantee': 'ADVISORY', 'read_only_enforced': True}


def _windows_sandbox(env, home):
    """The user's [windows] sandbox mode, so a worker never gets a weaker sandbox than the user chose."""
    configured = env.get('CODEX_HOME')
    root = Path(configured) if configured and Path(configured).is_absolute() else \
        Path(env.get('USERPROFILE') or home) / '.codex'
    path = root / 'config.toml'
    try:
        if not path.exists():
            return 'unelevated'
        if path.stat().st_size > _MAX_CONFIG:
            raise ValueError('oversized config')
        mode = tomllib.loads(path.read_text(encoding='utf-8')).get('windows', {}).get('sandbox', 'unelevated')
    except (OSError, UnicodeError, ValueError, AttributeError):
        raise AdapterError('SANDBOX_UNVERIFIED') from None
    if mode not in _WINDOWS_SANDBOXES:
        raise AdapterError('SANDBOX_UNVERIFIED')
    return mode


def guarantees(*, can_write):
    # Codex enforces its sandbox at runtime; a writable sandbox covers the whole workspace.
    return {'write_scope': 'ADVISORY' if can_write else 'ENFORCED'}


def prepare(executable, workspace, env, home, *, prompt, model, conversation_id, timeout, can_write, can_shell,
            effort=None, network=False):
    if (not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode('utf-8')) > 800000
            or not isinstance(model, str) or not _ID.fullmatch(model)
            or (conversation_id is not None and (not isinstance(conversation_id, str) or not _ID.fullmatch(conversation_id)))
            or (effort is not None and (not isinstance(effort, str) or not _EFFORT.match(effort)))
            or type(network) is not bool or (network and not can_write)
            or isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or not 0 < timeout <= 86400
            or type(can_write) is not bool or type(can_shell) is not bool):
        raise AdapterError('INVALID_INVOCATION')
    # The user's config.toml is not loaded: it can grant danger-full-access and MCP servers that run
    # outside the sandbox. Auth still comes from CODEX_HOME; only the Windows sandbox mode is copied.
    options = ['--ignore-user-config', '-c', 'windows.sandbox="%s"' % _windows_sandbox(env, home),
               '-c', 'sandbox_mode="%s"' % ('workspace-write' if can_write else 'read-only'),
               # Network only on an explicit per-turn grant: the sandbox does not stop reads of credential
               # files, so network plus reads could send them out. Writes stay in the workspace (and TEMP).
               '-c', 'sandbox_workspace_write.network_access=%s' % ('true' if network else 'false'),
               '-c', 'web_search="disabled"',
               '-c', 'approval_policy="never"', '--skip-git-repo-check', '-m', model]
    if effort is not None:
        options += ['-c', f'model_reasoning_effort="{effort}"']
    for feature in _DISABLED_FEATURES:
        options += ['--disable', feature]
    if conversation_id is None:
        argv = ['exec', '--json', *options, '-']
    else:
        argv = ['exec', 'resume', '--json', *options, conversation_id, '-']
    prompt += ('\n\nYou are a Coding Team worker turn. Commands run inside the Codex sandbox; '
               'report every check you ran and its outcome. Never start another agent or AI CLI. '
               'call search and read tools directly (rg, Select-String, Get-Content), not through variables, '
               'Invoke-Expression or nested shells, or the turn is rejected.')
    return _invocation(executable, workspace, env, argv, prompt.encode('utf-8'),
                       stdout_filter=_compact_stdout_line)


def _nested_rule(item):
    if item.get('type') in _NESTED_ITEMS:
        return 'collab_tool'
    command = item.get('command')
    if item.get('type') == 'command_execution' and isinstance(command, str) and _launches_worker(command):
        return 'worker_command'
    return None


def _nested(item):
    return _nested_rule(item) is not None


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
        if not events or any(not isinstance(event, dict) or not isinstance(event.get('type'), str)
                             for event in events):
            return failed('INVALID_OUTPUT')
        kinds = [event['type'] for event in events]
        terminals = [kind for kind in kinds if kind in ('turn.completed', 'turn.failed', 'error')]
        if kinds[0] != 'thread.started' or kinds.count('thread.started') != 1 or len(terminals) != 1:
            return failed('INVALID_OUTPUT')
        thread = events[0].get('thread_id')
        if not isinstance(thread, str) or not _ID.fullmatch(thread):
            return failed('INVALID_OUTPUT')
        if conversation_id is not None and thread != conversation_id:
            return failed('SESSION_MISMATCH')
        if kinds[-1] != terminals[0]:
            return failed('INVALID_OUTPUT')
        response = None
        violation = None
        violation_detail = None
        protected_read = False
        for event in events[1:-1]:
            item = event.get('item')
            if event['type'].startswith('item.'):
                if not isinstance(item, dict):
                    return failed('INVALID_OUTPUT')
                command = item.get('command')
                read_rule = (_protected_read_rule(command)
                             if item.get('type') == 'command_execution' and isinstance(command, str) else None)
                read_secret = read_rule is not None
                protected_read |= read_secret
                if violation is None:
                    nested_rule = _nested_rule(item)
                    if nested_rule is not None:
                        violation = 'NESTED_EXECUTION'
                        violation_detail = {'rule': nested_rule}
                    elif read_secret:
                        violation = 'PROTECTED_READ'
                        violation_detail = {'rule': read_rule}
                if event['type'] == 'item.completed' and item.get('type') == 'agent_message':
                    text = item.get('text')
                    if not isinstance(text, str):
                        return failed('INVALID_OUTPUT')
                    response = text
        if violation is not None:
            # A turn that read credential files may echo them: never forward its answer.
            if not protected_read and isinstance(response, str) and response.strip():
                result['response'] = response[:_UNTRUSTED_RESPONSE_LIMIT]
                result['response_untrusted'] = True
            result['detail'] = violation_detail
            return failed(violation)
        if terminals[0] != 'turn.completed' or capture.returncode != 0:
            return failed('CLI_FAILED')
        if not response or not response.strip():
            return failed('MISSING_RESPONSE')
        result.update(status='SUCCESS', reason='SUCCESS', conversation_id=thread, response=response)
        return result
    except (UnicodeError, ValueError, OSError, TypeError, RecursionError):
        return failed('INVALID_OUTPUT')
