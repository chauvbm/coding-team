# Maintenance and evaluation

Run the stdlib regression suite and `git diff --check` before publishing. When available, run the external skill-creator `scripts/quick_validate.py` too. CI runs the suite on Windows with Python 3.11 and 3.13, including historical decision replay and coding-pilot acceptance. A passing replay proves artifact/checker consistency, not that the current skill produced those decisions again.

For a substantial instruction change, use fresh independent evaluators with realistic requests. Export only inputs and operational resources with `scripts/export_evaluation_inputs.py`; keep the oracle and prior verdicts coordinator-only. Freeze acceptance checks before dispatch. Preserve failures and protocol corrections rather than changing expectations to obtain a pass. Review rationales and actual artifacts as well as structured scores. Instruction-scoped isolation is not a filesystem sandbox.

Blind export requires a nonempty case list. Explicit `--output` publication requires Windows and an unused destination path. The destination remains absent until the complete export is published. A forced stop can leave a sibling `.coding-team-eval-*` staging directory. Retry at the same destination and leave the staging directory alone until its exporter has stopped.

`tests/realistic_cases_v3.json` is a new protocol, separate from the frozen v2 evaluation. It distinguishes preparation from an actual ownership transfer and defines `can_write_affected` as permission for the immediate next implementation step; completion does not require another write. Four added situations cover unfinished work, unaddressed final-review rejection, legacy responsibility repair and unsupported cancellation. The [fresh v3 evaluation](evaluations/2026-11-01-protocol-v3/README.md) publishes raw responses and scores (14/16 with skill, 13/16 control), including remaining oracle limitations. No v2 scores are rewritten or counted as v3 results; no adjusted v3 pass score is substituted.

Measure context using an actual tokenizer/host telemetry when available. Word/character counts are useful size indicators but not measured input, output or reasoning tokens. Report unavailable token/cost data as null; account-wide quota deltas cannot attribute usage to a particular worker.

The [cross-module experiment](benchmarks/cross-module/README.md) preserves a frozen contract, pinned upstream source and five fresh attempts per condition. Replay its snapshots with the scorer; do not treat that replay as another live run. All ten snapshots passed the same 28-test ceiling. Preserve this tie and its unmatched-compute/timing limitations instead of selecting only favorable attempts or inferring cost from worker counts.

## Portable archives

Distribute a named committed revision, rather than zipping the working directory:

```text
git archive --format=zip --output=../coding-team-codex.zip HEAD
```

Use a new output filename if an archive already exists. Git archive includes only committed files, so local graphs, caches, private state and untracked artifacts stay out. `.gitattributes` makes text checkouts LF; historical published SHA256 values refer to UTF-8 text with LF newlines. Do not replace historical evidence merely to make it appear current.

Project-specific tools such as graph indexers are optional development aids, not skill prerequisites. Keep their generated files out of release archives and runtime instructions. New helpers should preserve policy and task history and should not claim to authenticate human authority or intercept native tools.

## Runtime-only installation package

For end users, run `python scripts/build_runtime_package.py --output ../coding-team-runtime.zip` from a stable checkout. Omit `--output` for a new temporary destination. Existing destinations are refused. This package includes LICENSE and the operational files explicitly listed in `scripts/runtime_resources.py` under `coding-team/`, plus a manifest with canonical UTF-8/LF hashes and sizes. The blind evaluation export uses the same inventory without LICENSE. Update the inventory when adding, renaming or removing an operational file; unlisted files are excluded even inside an operational directory. The source Git HEAD is informational: the package captures actual working-tree bytes, so commit and verify a stable checkout before release.

Extract into a staging directory and inspect `coding-team/runtime-package.json`. Place the extracted `coding-team` directory at `$env:USERPROFILE/.agents/skills/coding-team` so it directly contains `SKILL.md` and `scripts/`. Inspect and preserve any existing installation before replacing it.

After placing the skill in its installation directory, run `init` using `scripts/coding_team_policy.py`. Follow the [PowerShell instructions](README.md#initialize-saved-policy). Initialization creates missing state and preserves any valid state already saved. If it fails, inspect the error and preserve the existing state.

The builder does not install, modify policy or change global instructions. It rejects linked operational resources before creating output and requires a filesystem supporting atomic hard-link publication. The complete `git archive` above remains useful for expert review and reproducible evidence; it intentionally includes benchmark/evaluation artifacts and is not a smaller runtime package.
