# Repository maintenance pilot

This task uses actual unmodified source from coding-team-codex `6055037c`, not newly invented utility functions. [TASK.md](TASK.md) specifies transactional ledger commands and safe evaluation export. The acceptance contract and 15 tests were frozen before dispatch; their hashes and output hashes are recorded in [summary.json](results/summary.json).

| Mode | Distinct agents | Dispatches including role handoffs | Parallel implementation writers | Windows available checks |
| --- | ---: | ---: | ---: | --- |
| SOLO | 1 | 1 | 1 | 10 pass, 5 skipped |
| AUTO | 2 | 2 | 1 | 10 pass, 5 skipped |
| FULL_TEAM | 4 | 6 | 2 | 10 pass, 5 skipped |

SOLO used one coder and self-checks. AUTO added independent final QA. FULL_TEAM obtained three independent initial s1/p1 plan verdicts, recorded gate PASS in PLAN.json, then handed separate ledger/export files to two Developers concurrently and reused the independent QA for the stable integrated result. Extra plan/role handoffs count as dispatches, not additional people. The unmodified baseline fails acceptance.

In the historical local Windows runs above, the host lacked the privilege to create symlinks: 10 checks passed and five were skipped, not 15/15. Developer/QA reports separately distinguish native junction probes and simulated symlink metadata. CI runs the published-implementation regression on Windows only (`windows-latest`, Python 3.11 and 3.13). A successful replay verifies the frozen implementations, not a new model run.

```text
python benchmarks/repository-maintenance/score.py --workspace benchmarks/repository-maintenance/results/full_team
```

By default the scorer runs `acceptance-live.py`. It reuses the 15 frozen tests and changes only symlink creation in their setup. Each exact test ID must run once. All 15 passes give exit 0 with `passed_available_checks: true` and `accepted: true`. On Windows the five published symlink checks may count as coverage limits only when symlink creation raises WinError 50 (operation not supported) or 1314 (privilege not held). With only such limits it exits 0 with `passed_available_checks: true` and `accepted: false`; `coverage_limits` gives the reasons and `missing_successful_ids` gives the IDs. Invalid arguments, access denied, disk full, other I/O errors, unverified skips and expected failures give exit 1. Scoring runs emit one JSON report on stdout; execution errors give exit 2.

To replay the historical fixture itself, add `--frozen-replay`. It runs the unchanged `acceptance.py`, preserving its original symlink setup. In that mode the scorer can only classify the recorded skip text, and accepts coverage limits only for the same five IDs and recognized Windows codes. The frozen source and published results are unchanged.

The participants were separate native subagents, given the same baseline and no coordinator acceptance or peer-mode outputs. Isolation was instruction-scoped. Source/script snapshots, author reports, independent QA reports and the full-team plan gate are published; full tool/model transcripts are not. Self-check source files are not bundled. Root recorded delivery and gate observations, but reliable comparative elapsed times, token costs and observed model metadata were unavailable and remain null. No repair was made after hidden acceptance feedback.

This remains **one task, one run per mode, from the skill's own repository**. All modes passed the available checks, so this experiment does not establish a team quality or speed advantage. It does exercise actual parallel file ownership, a plan gate and integrated independent QA. Agent cancellation, contested-plan repair and post-QA code invalidation were not injected here. Broader real-repository, repeated, randomized and resource-matched comparisons remain necessary before efficiency claims.
