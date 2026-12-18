# Coding Team

Coding Team is a coding-agent skill for **Claude Code, Codex and Antigravity**. The app handling your chat is the **Leader**. It scopes the work, chooses workers, writes any required Spec and Plan, integrates and verifies changes, and performs authorized commits and pushes. Workers take bounded assignments through the host's native subagent tools or an enabled external integration.

[SKILL.md](SKILL.md) is the operational entry point. The [repository](https://github.com/chauvbm/coding-team) is licensed under [MIT](LICENSE).

## Install on Windows

Install Git and Python 3.11 or newer. The installer uses the Python standard library. Clone the canonical `main` branch into a source directory outside the installed skill folders. Run the preview and then the install for each app you use.

```powershell
$source = Join-Path $env:USERPROFILE 'src\coding-team'
git clone --branch main https://github.com/chauvbm/coding-team.git $source
Set-Location -LiteralPath $source

python scripts/coding_team.py install --platform claude-code --dry-run
python scripts/coding_team.py install --platform claude-code
python scripts/coding_team.py install --platform codex --dry-run
python scripts/coding_team.py install --platform codex
python scripts/coding_team.py install --platform antigravity --dry-run
python scripts/coding_team.py install --platform antigravity
```

Start a fresh chat after installation. To use a specific Python executable, call it with PowerShell's `&` operator and quote the executable and script paths when they contain spaces. The default is a user-scope install. For one project, add `--scope project --project-dir 'C:\path\to\project'` to both the preview and the install.

| App | User skill path | User agents path | Project skill / agents |
| --- | --- | --- | --- |
| Claude Code | `%USERPROFILE%\.claude\skills\coding-team` | `%USERPROFILE%\.claude\agents` | `.claude\skills\coding-team` / `.claude\agents` |
| Codex | `%USERPROFILE%\.agents\skills\coding-team` | `%USERPROFILE%\.codex\agents` | `.agents\skills\coding-team` / `.codex\agents` |
| Antigravity | `%USERPROFILE%\.gemini\config\skills\coding-team` | `%USERPROFILE%\.gemini\config\agents` | `.agents\skills\coding-team` / `.agents\agents` |

`CLAUDE_CONFIG_DIR` overrides the Claude Code user root. `CODEX_HOME` overrides the Codex agents and data root. The Codex skill stays under the home directory's `.agents` folder. The app controls skill availability and discovery through its skill settings. [Platform configs](platforms/codex.json), [Codex skill settings](https://learn.chatgpt.com/docs/build-skills#enable-or-disable-local-codex-skills)

### Upgrade, recover or uninstall

From an existing source checkout, update `main` and rerun the same install command and scope. A user-scope upgrade removes the legacy `coding-team-policy` block from global rules while preserving surrounding text. The worker state database keeps existing opt-ins and pending runs.

Before upgrading from the former Dot branch, use `/coding-team status` to check whether the Dot room is reserved. If it is, check the owning chat's pending runs and reconcile and acknowledge them before using the new cross-app workspace lease.

The installer previews collisions with `--dry-run`, backs up replaced files, and checks managed content against the SHA-256 manifest. Review conflicts before passing `--replace-unmanaged` for an unmanaged path or `--overwrite-modified` for an edited managed file. The installer rejects links, junctions and reparse points below managed roots. For an interrupted install, use `install --recover` with the original platform and scope. Recovery verifies all backup hashes and preserves subsequently changed files, reported as `kept_unexpected`.

```powershell
python scripts/coding_team.py install --help
python scripts/coding_team.py install --platform codex --recover
python scripts/coding_team.py doctor --platform codex
python scripts/coding_team.py check-config --platform codex
python scripts/coding_team.py uninstall --platform codex --dry-run
python scripts/coding_team.py uninstall --platform codex
```

Use `--remove-modified` to include edited managed files when uninstalling. The installer backs them up first. `doctor` checks managed files, role rendering, unfinished transactions and Superpowers discovery. `check-config` validates the adapter configuration and reports model availability as unverified. [Install and CLI reference](references/control-policy.md)

## Select workers by Leader app

| Leader app | Native workers | Managed external workers on Windows |
| --- | --- | --- |
| Claude Code | Claude Code subagents | Antigravity CLI (`agy`) and sandboxed Codex CLI (`codex exec`) |
| Codex Desktop | Codex subagents | Antigravity CLI (`agy`) and Dot over the official Codex CLI's separate `/dot` interface |
| Antigravity | Antigravity subagents | Native only |

External workers start OFF for each actual Leader chat and canonical workspace. Enable the provider in that chat. Agy and Codex CLI need the corresponding authenticated executable. The Leader inspects provider availability and chooses an eligible model for the assignment. Agy uses the allowed Gemini families, and Codex CLI uses the newest eligible Sol or Astra model in its family. [Executor priorities and worker model policy](references/cli-workers.md#executor-priorities)

When Codex Desktop leads and Dot is enabled, prefer Dot for eligible delegated work. The official Codex CLI must have access to the Dot room and connected computer. Dot run and reconcile use `uv`. The first setup prompts for a model and reasoning effort. Choose from the native picker or reply with a number from the visible list. Fresh batches require both choices. Dot coordinates up to six independent internal workers and relays their final results. A follow-up can reuse a worker from an acknowledged run with the original settings and scope. [Dot setup](references/control-policy.md#dot-worker-picker), [Dot dispatch and recovery](references/cli-workers.md#dot-worker)

## Chat commands

Send these in the Leader chat where Coding Team is available. The `$coding-team` prefix also works.

| Command | Leader app | Effect |
| --- | --- | --- |
| `/coding-team status` | All three | Show the chat, worker settings and role capabilities |
| `/coding-team help` | All three | List commands for the current Leader |
| `/coding-team agy on` | Claude Code, Codex Desktop | Allow new Agy turns |
| `/coding-team agy off` | Claude Code, Codex Desktop | Stop new Agy turns |
| `/coding-team codex on` | Claude Code | Allow new sandboxed Codex CLI turns |
| `/coding-team codex off` | Claude Code | Stop new Codex CLI turns |
| `/coding-team dot on` | Codex Desktop | Enable Dot and open the model and effort picker |
| `/coding-team dot off` | Codex Desktop | Stop new Dot batches |
| `/coding-team dot select agent` | Codex Desktop | Open the picker to change settings for fresh Dot batches |
| `/coding-team all on` | Claude Code, Codex Desktop | Enable all supported external workers for the current Leader, including Dot setup when applicable |
| `/coding-team all off` | Claude Code, Codex Desktop | Disable all supported external workers for the current Leader |

External worker controls require the actual runtime chat and workspace. Turning off a worker stops new work. The Leader can still reconcile and acknowledge existing work. If a picker closes during required setup, reply with a number from the active visible list. [Chat control reference](references/control-policy.md)

> Use Coding Team to fix the layout regression on the settings page. Review the affected files, assign the implementation and verify it independently at desktop and mobile widths.

## Roles and workflow

| Role | Responsibility | Capabilities in the role contract |
| --- | --- | --- |
| **Leader** | Scope, dispatch, Spec and Plan authorship, integration, delivery | Coordinates workers, verifies work and performs authorized Git actions |
| `ct-architect` | Architecture, interface contracts and file ownership | Read |
| `ct-researcher` | A focused code, documentation or root-cause question | Read and documentation lookup |
| `ct-developer` | Implement a bounded work item | Read, assigned-file edits and shell |
| `ct-test-engineer` | Derive, write and run tests on a stable snapshot | Read, test-file edits, shell and browser testing when available |
| `ct-reviewer` | Independently assess the implementation and report findings | Read |
| `ct-reviewer-verify` | Independently review and run authorized checks | Read and check commands |
| `ct-security` | Review security, performance and concurrency on the exact snapshot | Read |

Role capabilities describe the assignment. Available tools and guarantee levels depend on the executor. Native read-only roles have enforced file-write and delegation limits where the host provides an effective tool allowlist. Shell access makes no-delegation ADVISORY. Granting any MCP tool makes `ct-researcher` guarantees ADVISORY. On the Codex CLI worker route, the sandbox enforces read-only runs for roles without writes, while exact assigned-file boundaries for writers remain ADVISORY. Agy shell-enabled writers and Dot workers also use advisory scope instructions. Check the installed roles with `doctor` and verify actual changes. [Agent contracts](references/agent-contracts.md), [Model routing](references/model-routing.md)

1. **Scope and assign.** Keep routine L0 work with the Leader. For L1+ implementation, use an eligible worker according to the executor priorities and selected mode. Give each work item a clear outcome, acceptance criteria and one writer per file. Keep a visible checklist for multi-step work. Update the app's task list when the current session provides one, or refresh a Markdown checklist in chat. Before dispatch, announce the role ID, executor, requested model and effort. If an external worker cannot take the assignment, explain why before announcing the replacement.
2. **Plan and review.** For a formal Spec or Plan, the Leader authors it and obtains agreement from at least two distinct independent reviewers on its current version. Approve the Spec before drafting the Plan and the Plan before implementation. Initial reviewers inspect the same version independently and receive peer findings only after their first verdict.
3. **Route findings.** For a complex, material or disputed worker recommendation, the Leader requests at least one independent review and works toward agreement before adoption. Consolidate duplicate issues, route contested findings to the affected reviewers and reassess changes. For FULL_TEAM or another applicable consensus gate, require current Architect, Developer and QA acceptance, testable criteria and resolved BLOCKER or MAJOR issues. A pending or stale gate holds the covered work. L3 Gate 2 requires a current `ct-security` report independently checked by QA unless an authorized exception applies.
4. **Integrate and verify.** Verify the stable, integrated result, including staged, unstaged and untracked files. Check actual acceptance, reconcile external runs before releasing their workspace, and report which tests ran. Worker or model metadata does not supply gate approval. Dot's designated coordinator is the sole exception to the no-nested-delegation rule and can forward work to one internal worker layer.

[Workflow](references/workflow.md), [Adaptive planning](references/adaptive-planning.md), [Review, gates and disagreement](references/debate-governance.md), [Verification](references/quality-safety.md)

## Routing with Superpowers

Coding Team works on its own. Superpowers is an optional companion for parallel investigation and implementation with sequential review. Use **one primary orchestrator per phase**. Honor the user's explicit choice when it is available and allowed. For complex work that needs a formal Spec or Plan, enter Coding Team and follow adaptive planning before drafting it. For other work, apply this table from the top. [Superpowers](https://github.com/obra/superpowers), [Adaptive planning](references/adaptive-planning.md)

| Priority | Condition | Orchestrator |
| --- | --- | --- |
| 1 | L3 work with meaningful security, data-integrity, production or irreversible consequences | Coding Team |
| 2 | An architecture decision needs challenge, or the user asks for critique or consensus | Coding Team |
| 3 | Several interface contracts, schemas or APIs change | Prefer Coding Team |
| 4 | Several independent problems need investigation | Superpowers `dispatching-parallel-agents` for investigation, then reroute at the handoff |
| 5 | A clear plan exists and sequential review is enough | Superpowers `subagent-driven-development` |
| 6 | A small, low-impact L0 or bounded L1 task | `leader-direct` without a Coding Team claim. The Leader handles L0 and delegates L1 implementation according to executor priorities, with direct implementation in SOLO. |

Unmatched L2 work goes to Coding Team. Without Superpowers, priorities 4 and 5 automatically use Coding Team AUTO. File count alone does not determine the route. The Leader can run `orchestrator route --input FACTS.json` to check the decision using classified facts. The `status`, `claim`, `handoff`, `takeover` and `release` operations track ownership in `<main worktree>/.coding-team/orchestration.json`. Routing is ADVISORY. [Routing and ownership](references/orchestration.md), [Executor priorities](references/cli-workers.md#executor-priorities)

## Command-line reference

Run `python scripts/coding_team.py <command>` from the checkout for installer operations. For worker operations, use the installed skill's script and the assigned worktree as the working directory. The unified CLI returns one JSON object with exit code `0` for success, `1` for a valid negative result, or `2` for an input or execution error.

| Command | Purpose |
| --- | --- |
| `install --platform P [--dry-run]` | Install in user or project scope. Use `--dry-run` to preview, and `install --help` for conflict and Claude Code documentation MCP options. |
| `install --platform P --recover` | Recover an interrupted install in the original scope |
| `uninstall --platform P [--dry-run]` | Remove a managed installation. Use `--dry-run` to preview the removal. |
| `status [--platform P]` | Report current chat and worker state |
| `command "COMMAND" [--platform P]` | Apply a chat control from the current host context |
| `doctor [--platform P]` | Report installation health. Supports project scope and path. |
| `check-config [--platform P] [--input FILE]` | Validate the chosen configuration |
| `orchestrator OPERATION` | Route or transfer task ownership using `route`, `status`, `claim`, `takeover`, `handoff` or `release` |
| `external OPERATION PROVIDER --platform LEADER` | Inspect, run, reconcile or acknowledge a supported worker |

| External operation | Providers | Use |
| --- | --- | --- |
| `external inspect` | `agy`, `codex`, `dot` | Check provider or executable availability |
| `external run` | `agy`, `codex`, `dot` | Read the assignment as UTF-8 JSON on standard input. For follow-up, use a new run ID and the acknowledged parent run ID. |
| `external reconcile` | `dot` | Retrieve an existing uncertain result with the original assignment |
| `external ack` | `agy`, `codex`, `dot` | Acknowledge a completed run with actual verification evidence |

For Dot `run` and `reconcile`, invoke the script with `uv run --script '<skill-dir>/scripts/coding_team.py'` using the path to your installed skill. Use the Leader platform for `--platform` and the executor for `PROVIDER`. [Worker payloads and recovery](references/cli-workers.md)

## Verified platforms

| App | Published runtime smoke status | Recorded runtime |
| --- | --- | --- |
| Claude Code | [not yet verified](evaluations/2026-11-14-platform-smoke/claude-code.json) | Desktop 2.1.321, 2026-11-14 |
| Codex | not yet verified | Not run in the published record |
| Antigravity | not yet verified | Not run in the published record |

The published [release.json](evaluations/2026-11-14-platform-smoke/release.json) records the tested source revision, routing evidence and unrun checks. Runtime smoke reports are separate from local unit tests and config validation. Follow the [platform smoke kit](docs/smoke/platform-smoke.md) to verify an installed build.

## Maintainers

```powershell
python -m unittest discover -s tests -p 'test_*.py' -v
python scripts/coding_team.py check-config --platform codex
git diff --check
```

- Follow the [contribution workflow](CONTRIBUTING.md) and [runtime-only packaging guide](CONTRIBUTING.md#runtime-only-installation-package). Record the exact commit under review. Local graph files and test artifacts stay out of runtime packages.
- Use the [behavioral fixture](tests/orchestration_cases_v2.json), [input exporter](scripts/export_evaluation_inputs.py) and [results checker](tests/check_behavioral_results.py) for blind evaluations. Keep expected results and earlier verdicts with the coordinator. [Evaluation workflow](CONTRIBUTING.md#runtime-smoke-tests-and-behavioral-evaluation-outside-ci)
- See the [role catalog](agents/roles/roles.json), [governance defaults](references/governance-defaults.json), [optional task ledger](references/task-ledger.md) and its [helper CLI](scripts/task_ledger.py) for operational contracts. The platform adapter files define native paths and capability mappings. [Claude Code](platforms/claude-code.json), [Codex](platforms/codex.json), [Antigravity](platforms/antigravity.json)
