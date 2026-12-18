# Restore point before Dot integration

This checkpoint records Coding Team before managed Dot dispatch. The source baseline is `e43acd479b92ae53b7a5c6a5c59fccec78032dd3` on `codex/agy-cli-headless`. The annotated tag `pre-dot-integration-20261218` includes this note. The checkpoint retains the existing Antigravity CLI worker controls and the Codex, Claude Code and Antigravity install paths.

To suspend Dot after a rollout, send `/coding-team dot off` in the affected Codex chat. Reconcile any assignment already sent before reusing its workspace.

To restore the previous runtime, check out `pre-dot-integration-20261218` in a separate directory and run its installer at the same scope used for the original install. For user-scope installs, use the commands below.

```powershell
python scripts/coding_team.py install --platform codex --scope user
python scripts/coding_team.py install --platform claude-code --scope user
python scripts/coding_team.py install --platform antigravity --scope user
```

Run `doctor --platform <platform> --scope user` with the same script for each restored installation. Inspect any modified-file conflict before approving a replacement. The installer records managed files and keeps transaction backups. The tag lets you restore without changing the history of a shared branch.
