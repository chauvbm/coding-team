# Coding Team

Repository: [chauvbm/coding-team](https://github.com/chauvbm/coding-team).

Coding Team coordinates role-scoped implementation and independent verification on **Claude Code**, **Codex** and **Antigravity**. The Leader (the main chat agent) coordinates the work, authors any required Spec and Plan, integrates and verifies results, handles authorized commits and pushes, and completes small, quick tasks directly. The Leader delegates substantial investigation, implementation, testing, review and repair to eligible workers under the [executor priorities](references/cli-workers.md#executor-priorities) and [governance defaults](references/governance-defaults.json). When Superpowers is installed, coding-team routes each task phase to exactly one orchestrator.

This README is a guide for users, maintainers and reviewers. [SKILL.md](SKILL.md) is the operational entrypoint and its linked references define the workflow; the README adds no authority, approvals or competing rules. Licensed under [MIT](LICENSE).

When complex work calls for a formal Spec or Plan, follow [adaptive planning](references/adaptive-planning.md). The Leader writes each artifact and selects at least two independent reviewers for it, including eligible CLI workers when useful. Once reviewers agree on the current version, the Leader approves and continues within the authorized scope and architecture. A new scope expansion or major architectural change requires user approval. Small, clear work can use direct work or a checklist. Runtime enforcement is ADVISORY.

## Install

Requires Git and Python 3.11 or newer (standard library only). Installation is done by one CLI, `scripts/coding_team.py`, run from a source checkout. Clone the repository to a **source directory of your choice** (not into the skill directory itself): `install` copies the skill, the rendered role agents and the platform config into the platform's own locations, transactionally, with backups and a SHA-256 manifest.

The default user-scope install makes Coding Team available across the app's projects. The app can select the enabled skill automatically when the task matches its description. Use the app's skill settings to control availability. `--scope project --project-dir DIR` installs the skill and agents into one project and uses the user-level install lock and backups.

Preview the installation with `install --dry-run` to see planned changes and conflicts before writing any files. When upgrading a user-scope installation, this includes removal of the marked rules block from older releases.

Every CLI call prints exactly one JSON object; exit 0 = success, 1 = valid but negative, 2 = error or conflict. Start a fresh chat after installing so the platform loads the new skill and agents. The examples use `python`; use your actual interpreter (for example `python3`), and in PowerShell quote paths with spaces and use the call operator (`& 'C:\path\python.exe' 'C:\src\coding-team\scripts\coding_team.py' ...`).

### Claude Code

Installs the skill in `skills/coding-team` and role agents in `agents/` under `CLAUDE_CONFIG_DIR` (default `~/.claude`).

```sh
git clone https://github.com/chauvbm/coding-team.git ~/src/coding-team
python ~/src/coding-team/scripts/coding_team.py install --platform claude-code --dry-run
python ~/src/coding-team/scripts/coding_team.py install --platform claude-code
```

Optional documentation MCP for `ct-researcher` (Claude Code only, repeatable). For example, with the Context7 MCP server configured in Claude Code:

```sh
python ~/src/coding-team/scripts/coding_team.py install --platform claude-code \
  --docs-mcp mcp__context7__resolve-library-id --docs-mcp mcp__context7__query-docs
```

Without `--docs-mcp`, `ct-researcher` looks documentation up with `WebFetch`/`WebSearch` only and keeps ENFORCED no-write and no-delegation guarantees. Granting any MCP tool makes `ct-researcher` guarantees ADVISORY: a tool name proves nothing about what the server can do, so even a documentation server is not treated as read-only.

### Codex

Installs the skill into `~/.agents/skills/coding-team` and role agents under `CODEX_HOME/agents` (default `~/.codex/agents`).

```sh
git clone https://github.com/chauvbm/coding-team.git ~/src/coding-team
python ~/src/coding-team/scripts/coding_team.py install --platform codex --dry-run
python ~/src/coding-team/scripts/coding_team.py install --platform codex
```

On Codex the commands also accept the `$coding-team` prefix. The installed metadata permits automatic invocation. Disable Coding Team through the Codex skill settings when you want to remove it from discovery. Codex role files omit the model so the Leader can select it at dispatch. [Codex skill settings](https://learn.chatgpt.com/docs/build-skills#enable-or-disable-local-codex-skills)

#### Antigravity CLI worker

On Windows, open your project in Codex and send `/coding-team agy on` in the Leader chat with the official `agy` CLI installed and authenticated. This opt-in is OFF by default and belongs to that chat and workspace. When the [executor priorities](references/cli-workers.md#executor-priorities) select Agy, the Leader checks the available models and quota, chooses a model, starts a headless turn in the workspace, and reviews the result. A follow-up can resume the exact CLI conversation. Use `/coding-team agy off` to stop new turns and `/coding-team status` to inspect your settings. [CLI worker guide](references/cli-workers.md)

#### Dot worker

When the Codex desktop app leads on Windows, send `/coding-team dot on` to enable Dot for that chat and workspace. The Leader posts each numbered list in chat, opens the picker as the last visible action and waits. If the picker closes, send the number from the active list. If either setting is missing, setup waits without a deadline and requires both choices before Dot can start a fresh batch. Run `/coding-team dot agent` to open the picker again or `/coding-team dot off` to stop new batches. [Dot worker picker](references/control-policy.md#dot-worker-picker)

Dot is the first choice for eligible delegated assignments. It coordinates batches of up to six independent coding, testing or review assignments through the official Codex CLI's `/dot` interface. The Leader verifies changes before releasing the workspace. Follow-ups use the existing worker and its original configuration. [Dot worker guide](references/cli-workers.md#dot-worker)

### Antigravity

Installs the skill in `config/skills/coding-team` and role agents in `config/agents` under `~/.gemini`.

```sh
git clone https://github.com/chauvbm/coding-team.git ~/src/coding-team
python ~/src/coding-team/scripts/coding_team.py install --platform antigravity --dry-run
python ~/src/coding-team/scripts/coding_team.py install --platform antigravity
```

### Runtime-only package

Instead of installing from a full clone, a maintainer can build a smaller ZIP with `python scripts/build_runtime_package.py [--platform P] --output ../coding-team.zip`. It contains `LICENSE`, `SKILL.md`, `agents`, `platforms`, `references` and `scripts`, plus a hash manifest, under `coding-team/`. Extract the ZIP and run `install` from the extracted `coding-team/scripts/coding_team.py`. See [runtime packaging](CONTRIBUTING.md#runtime-only-installation-package).

### Conflicts, recovery and uninstall

`install` never overwrites silently:

| Situation | Default | Flag that allows it |
| --- | --- | --- |
| A file coding-team installed was edited by you (hash differs from the manifest) | conflict, exit 2, nothing written | `--overwrite-modified` (backed up first) |
| A target exists but coding-team does not manage it (for example an old git clone) | conflict, exit 2, nothing written | `--replace-unmanaged` (backed up first, each path listed) |
| A symlink, junction or reparse point below the managed roots | refused | none; a link at or above the config root (a location you chose) is allowed |

Backups go to `coding-team/backups/<timestamp>/` in the app's data directory. A normal error rolls the transaction back and keeps the backup. If a process stops mid-install and leaves a journal, recover the installation before running `install` or `uninstall` again.

```sh
python ~/src/coding-team/scripts/coding_team.py install --platform <p> --recover
```

`--recover` takes only `--platform`, `--scope` and `--project-dir`. It verifies every backup hash first (a missing or mismatched backup restores nothing and keeps the journal), restores each target, and does not overwrite or delete files you changed after the crash (they are listed in `kept_unexpected`).

`uninstall --platform <p> [--dry-run] [--remove-modified]` removes unmodified managed files. Add `--remove-modified` to include edited managed files after backing them up.

### Check the installation: `doctor`

```sh
python ~/src/coding-team/scripts/coding_team.py doctor --platform <p>
```

`doctor` reports the manifest and managed files, unfinished journals, legacy rules requiring cleanup, role readiness, model configuration and Superpowers discovery. The Leader checks which skills the current session offers. An installed copy infers its platform from its manifest.

### Upgrade an existing installation

Run the same user-scope install command to upgrade. The installer removes the old `coding-team-policy` block from the app's global rules file and preserves the text around it. The app's skill settings control availability after the upgrade. Existing Agy opt-ins and pending runs continue in the same local database.

For a very old clone inside the skill directory, preview the replacement and review any unmanaged conflicts before using `--replace-unmanaged`.

## Commands

Send these commands in a chat where the app makes Coding Team available. The Leader handles them through `scripts/coding_team.py`. [Chat controls](references/control-policy.md)

| Command | Effect |
| --- | --- |
| `/coding-team status` | Show worker settings and capabilities by agent role for this chat |
| `/coding-team help` | List the commands |
| `/coding-team agy on` | Allow this Codex chat to use Agy in the current worktree |
| `/coding-team agy off` | Stop new Agy turns for this chat and worktree |
| `/coding-team dot on` | Enable Dot in this chat and worktree and open its model and effort picker |
| `/coding-team dot agent` | Choose the model and effort for fresh Dot batches while Dot is ON |
| `/coding-team dot off` | Stop new Dot batches for this chat and worktree |
| `/coding-team all on` | Enable supported CLI workers together and open the picker when Dot is enabled |
| `/coding-team all off` | Disable Agy and Dot together for this chat and worktree |

Both workers start OFF for each chat and worktree. The controls use the actual Codex chat ID and canonical workspace path on Windows. The `all` commands update both settings atomically. Turning workers off stops new assignments. The Leader can still reconcile work already started.

Then ask, for example:

> Use coding-team to repair this bug with proportionate delegation and independent verification. Preserve unrelated changes.

## Guarantees per platform

Each rendered agent states its guarantees, and `doctor` reports the same matrix. ENFORCED appears only where a runtime mechanism exists; ADVISORY means the worker is instructed, not prevented. Never treat ADVISORY as a safety guarantee.

| Guarantee | Claude Code | Codex | Antigravity |
| --- | --- | --- | --- |
| No file writes for `ct-architect`, `ct-researcher`, `ct-reviewer`, `ct-security` | ENFORCED (tool allowlist without write, shell or agent tools) | ADVISORY (subagents inherit the parent sandbox) | ENFORCED (tool allowlist, command execution off) |
| No delegation for those read-only roles | ENFORCED (no `Agent` tool) | ADVISORY | ENFORCED (no subagent tools) |
| `ct-researcher` with `--docs-mcp` | ADVISORY for both | n/a | n/a (`inheritMcp: false`) |
| No delegation for `ct-developer`, `ct-test-engineer`, `ct-reviewer-verify` | ADVISORY | ADVISORY | ADVISORY |
| `ct-reviewer-verify` read-only behavior and command limits | ADVISORY | ADVISORY | ADVISORY |
| Writing only assigned files / only tests | ADVISORY | ADVISORY | ADVISORY |
| Model used by a worker | requested model recorded; effective model only from runtime metadata, else `unverified` | same | same |
| Orchestrator routing and ownership checks | ADVISORY | ADVISORY | ADVISORY |

Shell access makes no-delegation ADVISORY: a shell can start another agent or AI CLI, so roles with a shell are told not to, but nothing stops them. Granting any MCP tool, `browser_testing` or inherited MCP likewise rules out ENFORCED. A model name that is valid in `platforms/<platform>.json` does not mean your account can use it; see [model routing](references/model-routing.md).

## Routing with Superpowers

Each task phase has exactly one primary orchestrator. First match wins; an explicit user choice wins unless safety policy forbids it:

1. L3 (security, integrity, production or irreversible consequences): coding-team.
2. Architecture conflict, or the user asks for critique/consensus: coding-team.
3. Several interface contracts, schemas or APIs change: prefer coding-team.
4. Several independent problems to investigate: Superpowers dispatching-parallel-agents (investigation only), then route again.
5. Plan exists, scope clear, sequential review suffices: Superpowers subagent-driven-development.
6. Small, low-impact (L0 or bounded L1): the Leader works directly.

An L2 task that matches no earlier condition goes to coding-team. File count alone is never the criterion. Without Superpowers in the session, rows 4 and 5 go to coding-team AUTO. `orchestrator route --input FACTS.json` applies the table deterministically to facts the Leader classified; `orchestrator status|claim|handoff|takeover|release` keep per-repository ownership in `<main worktree>/.coding-team/orchestration.json`. Routing remains ADVISORY: nothing prevents another orchestrator from starting by itself. Details, handoff records and owner tokens: [orchestration](references/orchestration.md).

## Verified platforms

| Platform | Runtime smoke test | Runtime version | Date |
| --- | --- | --- | --- |
| Claude Code | not yet verified | - | - |
| Codex | not yet verified | - | - |
| Antigravity | not yet verified | - | - |

This table is filled only from a published smoke record, `evaluations/<date>-platform-smoke/release.json` (per-platform results in `evaluations/<date>-platform-smoke/<platform>.json`), produced with the [platform smoke kit](docs/smoke/platform-smoke.md). Passing unit tests and a valid platform config do not verify a runtime.

## Known limitations

- `browser_testing` has no provider-detection config, and the unsafe Playwright tools (`browser_run_code_unsafe`, `browser_file_upload`) are instructed against in `ct-test-engineer`, not disabled at runtime. The guarantee stays ADVISORY.

## Repository map

| File | Purpose |
| --- | --- |
| [SKILL.md](SKILL.md) | Entry point: routing, levels, modes, roles and essential gates |
| [orchestration.md](references/orchestration.md) | Orchestrator routing, ownership state, handoff and tokens |
| [workflow.md](references/workflow.md) | Work selection, dependencies, ownership and integration |
| [adaptive-planning.md](references/adaptive-planning.md) | Scoped Spec and Plan review and approval sequence |
| [agent-contracts.md](references/agent-contracts.md) | Roles, actual guarantees and handoff contents |
| [model-routing.md](references/model-routing.md) | Preferred Tier, Requested Model, Effective Model |
| [debate-governance.md](references/debate-governance.md) | Issues, evidence, counters, termination and approvals |
| [quality-safety.md](references/quality-safety.md) | Verification, recovery and accurate reporting |
| [control-policy.md](references/control-policy.md) | Commands, state, chat identity and the CLI |
| [cli-workers.md](references/cli-workers.md) | CLI opt-in, model and quota discovery, dispatch and resume |
| [task-ledger.md](references/task-ledger.md) | Optional durable task records and readiness |
| [governance-defaults.json](references/governance-defaults.json) | Single source of numeric defaults |
| [roles.json](agents/roles/roles.json) | Role capabilities; contracts in `agents/roles/ct-*.md` |
| `platforms/<platform>.json` | Paths, tiers, role tiers and tool mapping per platform ([claude-code](platforms/claude-code.json), [codex](platforms/codex.json), [antigravity](platforms/antigravity.json)) |
| [coding_team.py](scripts/coding_team.py) | Unified CLI: install, uninstall, status, command, doctor, check-config, orchestrator |
| [task_ledger.py](scripts/task_ledger.py) | Atomic ledger updates and readiness checks |

Generated `graphify-out/` files are local development aids and not needed to review or run the skill.

## Checks you can run locally

From the repository root:

```text
python -m unittest discover -s tests -p "test_*.py" -v
python scripts/coding_team.py check-config --platform claude-code
git diff --check
```

The suite covers CLI controls, installer transactions and recovery, legacy rules cleanup, external worker state, platform configs, role rendering, orchestrator routing and the task ledger. Use an isolated profile and fixture chat identity for local CLI tests. The [platform smoke kit](docs/smoke/platform-smoke.md) covers testing the skill on a real runtime.

## Independent behavioral evaluation

The decision fixture is [orchestration_cases.json](tests/orchestration_cases.json): `instructions`, scenario `input` and expected `checks` for the orchestrator-routing and gate cases.

A separate coordinator prepares blind inputs with the exporter, which copies `SKILL.md`, `references`, `scripts`, `agents` and `platforms` and one input file per case, omitting tests, expected checks and published results:

```text
python scripts/export_evaluation_inputs.py --cases tests/orchestration_cases.json
```

`--output` must name a new directory outside this repository. Give a fresh evaluator only the exported skill and its inputs, never the checks, the scorer or earlier verdicts; copying files is not a sandbox. Score the returned JSON arrays from the original repository:

```text
python tests/check_behavioral_results.py --cases tests/orchestration_cases.json path/to/responses.json
```

The checker exits 0 when every case is present and passes, 1 on decision failures. Read the rationales too: structured answers can pass while hiding contradictions. For sequential cases, reveal each input only after the previous response.

## Brief for a specialist reviewer

Review the exact branch or commit you were given and record `git rev-parse HEAD` first. A suitable static review request:

> Review this skill at the checked-out commit. Read README.md, SKILL.md, the linked references, scripts, platform configs and tests. Work read-only apart from isolated test artifacts; do not install the skill or change live configuration. Check instruction consistency, guarantee labels (ENFORCED only with a runtime mechanism), installer safety, routing and ownership, review independence and whether tests can pass unsafe decisions. For each finding give severity, file/line evidence, a failure scenario and the smallest correction. Distinguish executed checks from unrun ones and runtime enforcement from instructions.

A static reviewer may read the expected checks; a blind behavioral evaluator must not. See [CONTRIBUTING.md](CONTRIBUTING.md) for maintenance, packaging and the smoke/evaluation workflow.
