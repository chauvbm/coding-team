"""Resources shared by the runtime archive builder and skill installer."""

_CODEX_ONLY = frozenset({
    'references/dot-batch-prompt.md',
    'references/dot-followup-prompt.md',
    'scripts/ct_dot_batch.py',
    'scripts/ct_dot_models.py',
    'scripts/ct_dot_review.py',
    'scripts/ct_dot_worker.py',
})


def includes_resource(platform: str | None, relative_path: str) -> bool:
    """Whether a POSIX relative path belongs to this platform or an all-platform bundle."""
    return platform in (None, 'codex') or relative_path not in _CODEX_ONLY
