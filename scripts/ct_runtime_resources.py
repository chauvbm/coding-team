"""Resources shared by runtime delivery tools and platform filtering in the installer."""
import json
import os
from pathlib import Path
import stat


_PLATFORM_RESOURCES = {
    'antigravity': 'platforms/antigravity.json',
    'claude-code': 'platforms/claude-code.json',
    'codex': 'platforms/codex.json',
}
_CODEX_ONLY = (
    'references/dot-batch-prompt.md',
    'references/dot-followup-prompt.md',
    'scripts/ct_dot_batch.py',
    'scripts/ct_dot_models.py',
    'scripts/ct_dot_review.py',
    'scripts/ct_dot_worker.py',
)
RESOURCE_PATHS = (
    'SKILL.md',
    'agents/openai.yaml',
    'agents/roles/ct-architect.md',
    'agents/roles/ct-developer.md',
    'agents/roles/ct-researcher.md',
    'agents/roles/ct-reviewer.md',
    'agents/roles/ct-security.md',
    'agents/roles/ct-test-engineer.md',
    'agents/roles/roles.json',
    *_PLATFORM_RESOURCES.values(),
    'references/adaptive-planning.md',
    'references/agent-contracts.md',
    'references/cli-workers.md',
    'references/control-policy.md',
    'references/debate-governance.md',
    'references/governance-defaults.json',
    'references/model-routing.md',
    'references/orchestration.md',
    'references/quality-safety.md',
    'references/task-ledger.md',
    'references/worker-model-policy.json',
    'references/workflow.md',
    'scripts/build_runtime_package.py',
    'scripts/coding_team.py',
    'scripts/ct_agy_cli.py',
    'scripts/ct_cli_process.py',
    'scripts/ct_cli_windows_job.py',
    'scripts/ct_cli_worker_state.py',
    'scripts/ct_cli_workers.py',
    'scripts/ct_codex_cli.py',
    'scripts/ct_install.py',
    'scripts/ct_orchestration.py',
    'scripts/ct_platform.py',
    'scripts/ct_roles.py',
    'scripts/ct_rules.py',
    'scripts/ct_runtime_resources.py',
    'scripts/ct_storage.py',
    'scripts/ct_worker_models.py',
    'scripts/export_evaluation_inputs.py',
    'scripts/task_ledger.py',
    *_CODEX_ONLY,
)


def includes_resource(platform: str | None, relative_path: str) -> bool:
    """Whether a POSIX relative path belongs to this platform or an all-platform bundle."""
    return platform in (None, 'codex') or relative_path not in _CODEX_ONLY


def _resource_mode(path, name):
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise ValueError('missing runtime resource: ' + name) from None
    reparse = getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if stat.S_ISLNK(info.st_mode) or reparse:
        raise ValueError('linked resource rejected: ' + name)
    return info.st_mode


def _platform_metadata(path):
    try:
        if not stat.S_ISREG(_resource_mode(path, path.name)):
            return None
        metadata = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(metadata, dict):
        return None
    version, platform = metadata.get('schema_version'), metadata.get('platform')
    if type(version) is int and version == 1 and isinstance(platform, str) and platform in _PLATFORM_RESOURCES:
        return metadata
    return None


def _manifest_platform(root):
    # A checkout can have private local files, including a stale archive manifest.
    if os.path.lexists(root / '.git'):
        return None
    manifest = _platform_metadata(root / 'runtime-package.json')
    if manifest is None:
        scope = _platform_metadata(root / 'evaluation-scope.json')
        if scope is None or scope.keys() != {'schema_version', 'platform'}:
            return None
        platform = scope['platform']
    else:
        platform = manifest['platform']
        files = manifest.get('files')
        if (manifest.get('source_kind') != 'working_tree'
                or manifest.get('text_encoding') != 'UTF-8/LF'
                or not isinstance(files, dict)
                or files.keys() & _PLATFORM_RESOURCES.values() != {_PLATFORM_RESOURCES[platform]}):
            return None
    deployed = {name for name in _PLATFORM_RESOURCES.values() if os.path.lexists(root / name)}
    return platform if deployed == {_PLATFORM_RESOURCES[platform]} else None


def select_resources(source_root, *, include_license=False, platform=None):
    """Validate every selected file and containing directory before output."""
    root = Path(source_root).absolute()
    if not stat.S_ISDIR(_resource_mode(root, str(root))):
        raise ValueError('incorrect runtime resource type: ' + str(root))
    root = root.resolve()
    if platform is None:
        platform = _manifest_platform(root)
    names = RESOURCE_PATHS
    if platform is not None:
        if not isinstance(platform, str) or platform not in _PLATFORM_RESOURCES:
            raise ValueError(f'unknown platform: {platform!r}')
        platform_file = _PLATFORM_RESOURCES[platform]
        names = tuple(name for name in names
                      if includes_resource(platform, name)
                      and (not name.startswith('platforms/') or name == platform_file))
    if include_license:
        names = ('LICENSE', *names)

    directories = {root}
    files = []
    for name in names:
        relative = Path(name)
        parent = root
        for part in relative.parts[:-1]:
            parent /= part
            if parent not in directories:
                directory = parent.relative_to(root).as_posix()
                if not stat.S_ISDIR(_resource_mode(parent, directory)):
                    raise ValueError('incorrect runtime resource type: ' + directory)
                directories.add(parent)
        path = root / relative
        if not stat.S_ISREG(_resource_mode(path, name)):
            raise ValueError('incorrect runtime resource type: ' + name)
        files.append(path)
    return root, sorted(files), platform
