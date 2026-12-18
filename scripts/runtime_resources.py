"""Explicit operational file inventory shared by both delivery tools."""
from pathlib import Path
import stat


RESOURCE_PATHS = (
    'SKILL.md',
    'agents/openai.yaml',
    'references/adaptive-planning.md',
    'references/agent-contracts.md',
    'references/control-policy.md',
    'references/debate-governance.md',
    'references/governance-defaults.json',
    'references/model-profiles.json',
    'references/model-routing.md',
    'references/quality-safety.md',
    'references/task-ledger.md',
    'references/workflow.md',
    'scripts/build_runtime_package.py',
    'scripts/check_model_profiles.py',
    'scripts/coding_team_policy.py',
    'scripts/export_evaluation_inputs.py',
    'scripts/runtime_resources.py',
    'scripts/task_ledger.py',
)


def _resource_mode(path, name):
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise ValueError('missing runtime resource: ' + name) from None
    reparse = getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if stat.S_ISLNK(info.st_mode) or reparse:
        raise ValueError('linked resource rejected: ' + name)
    return info.st_mode


def select_resources(source_root, *, include_license=False):
    """Validate every selected file and containing directory before output."""
    root = Path(source_root).absolute()
    if not stat.S_ISDIR(_resource_mode(root, str(root))):
        raise ValueError('incorrect runtime resource type: ' + str(root))
    root = root.resolve()
    directories = {root}
    files = []
    names = ('LICENSE', *RESOURCE_PATHS) if include_license else RESOURCE_PATHS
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
    return root, sorted(files)
