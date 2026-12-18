# Maintenance and evaluation

## Branch workflow

Work on a feature branch, never directly on `main`. Before publishing, run the stdlib suite and `git diff --check`, get the change reviewed, and only then push the branch and open a pull request. After pushing, confirm CI passed on the exact commit you pushed. Do not push unreviewed work to make CI run.

```text
python -m unittest discover -s tests -p "test_*.py" -v
git diff --check
```

CI runs the suite on Windows with Python 3.11 and 3.13. A passing suite proves the code and the documents agree; it does not show that an agent on a real runtime follows them. When available, also run the external skill-creator `scripts/quick_validate.py`.

Code is Python 3.11+ standard library only. Text files are UTF-8 without BOM, with LF newlines. Keep the guarantee rules intact: write `ENFORCED` only where a runtime mechanism exists, and never let a role with a shell, browser testing or any MCP tool report `no_file_write` or `no_delegate` as ENFORCED.

## Runtime smoke tests and behavioral evaluation (outside CI)

Neither runs in CI: they need a real, signed-in Claude Code, Codex or Antigravity runtime.

- **Platform smoke test:** follow [the smoke kit](docs/smoke/platform-smoke.md) with [the result template](docs/smoke/result-template.json). It installs into a throwaway project with `--scope project`, checks dispatch, model override, isolation, no nesting, runtime failures and the blind routing evaluation, and stores results in `evaluations/<YYYY-MM-DD>-platform-smoke/<platform>.json`. Record `NOT_RUN` with a reason instead of guessing. The README's "Verified platforms" table is updated only from a published `release.json` in that directory.
- **Behavioral evaluation:** for a substantial instruction change, use fresh independent evaluators with realistic requests. Export only inputs and operational resources with `scripts/export_evaluation_inputs.py --cases <fixture>` (it copies `SKILL.md`, `references`, `scripts`, `agents` and `platforms`, never tests, checks or results); keep the oracle and earlier verdicts coordinator-only; score with `tests/check_behavioral_results.py --cases <fixture> <responses...>`. Freeze acceptance checks before dispatch. Preserve failures and protocol corrections rather than changing expectations to obtain a pass. Review rationales and actual artifacts as well as structured scores. Instruction-scoped isolation is not a filesystem sandbox.

Blind export requires a nonempty case list. An explicit output directory must be unused and outside the source. On Windows the destination appears when the export is complete. If the process is stopped, leave its sibling staging directory alone until the exporter has stopped.

Keep recorded results, including failures and protocol corrections, with their original expectations.

Legacy benchmark code and recorded replays remain available on the historical Windows hardening branch.

Measure context with an actual tokenizer or host telemetry when available. Word/character counts are size indicators, not measured tokens. Report unavailable token/cost data as null; account-wide quota deltas cannot attribute usage to a particular worker.

## Portable archives

Distribute a named committed revision rather than zipping the working directory:

```text
git archive --format=zip --output=../coding-team.zip HEAD
```

Use a new output filename if an archive already exists. Git archive includes only committed files, so local graphs, caches, private state and untracked artifacts stay out. `.gitattributes` makes text checkouts LF.

Project-specific tools such as graph indexers are optional development aids, not skill prerequisites. Keep their generated files out of release archives and runtime instructions.

## Runtime-only installation package

```text
python scripts/build_runtime_package.py --output ../coding-team.zip
python scripts/build_runtime_package.py --platform claude-code --output ../coding-team-claude-code.zip
```

Run from a stable, committed checkout. Omit `--output` for a new temporary destination (`coding-team.zip` in a fresh temporary directory). The package contains `LICENSE`, `SKILL.md`, `agents` (including `agents/roles`), `platforms`, `references` and `scripts` under `coding-team/`, plus `runtime-package.json` with canonical UTF-8/LF hashes and sizes. Dot runtime files ship in the combined and Codex bundles and install only for Codex. A package filtered by `--platform P` can install only platform P. Tests, local planning documents, evaluations, Git metadata, graphs and caches are outside the runtime bundle. The runtime package and blind export share the file inventory in `scripts/ct_runtime_resources.py`. Update it when a file must ship in those outputs. The manifest records source HEAD and the actual packaged working-tree bytes.

To install from it, extract into a staging directory, inspect the manifest, then run `coding-team/scripts/coding_team.py install --platform P --dry-run` and `install --platform P` from the extracted copy. The installer copies `scripts/*.py` except the maintainer tools `export_evaluation_inputs.py` and `build_runtime_package.py`. The builder rejects linked resources before creating the archive and requires a filesystem supporting atomic hard-link publication.

For the phase-one CLI workflow, follow [the CLI worker guide](references/cli-workers.md). Check `/coding-team status`, enable `/coding-team agy on` in the test context, inspect models and quota, run a bounded task, verify the workspace diff, and acknowledge the stopped run. Use disposable homes and workspaces for installer/controller tests. For a real CLI smoke, record the chosen and observed model, conversation ID, continuation evidence, process-tree stop evidence and actual file changes. Record any runtime check that did not run.
