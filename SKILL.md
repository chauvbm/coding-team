---
name: coding-team
description: "Use for complex coding work that needs a Spec, Plan, coordinated delegation or independent review. Route to role-scoped subagents and handle /coding-team status, help and CLI worker controls. Routine explanations and small edits can stay with the Leader."
---

# Coding Team

Use the smallest amount of coordination that improves the result. On every platform, the Leader coordinates work, integrates results, verifies evidence, owns authorized commits and pushes, and reports the outcome. Handle quick, small tasks directly. Delegate substantial investigation, implementation, testing, review and repairs unless the user selects SOLO. Follow higher-priority instructions, project rules and the user's authorization. This skill adds no permissions.

When complex work needs a formal Spec or Plan, or adopts one, apply [adaptive planning](references/adaptive-planning.md) before drafting or presenting it. Leader personally writes and revises both. For each artifact, require current agreement from at least two distinct independent subagents selected for its actual review questions. Eligible external CLI workers can review. Leader approves each artifact and proceeds when it fits authorized scope and architecture. Ask for user approval for a new scope expansion or major architecture change, or when the user explicitly requires it. Approve the Spec before drafting the Plan and the Plan before implementation. Small, clear work can use direct work or a checklist. Adaptive planning uses flexible reviewer roles. Runtime enforcement is ADVISORY.

## Choose the orchestrator

Each phase of a task has one primary orchestrator. Apply top to bottom, first match wins; an explicit user choice wins unless safety policy forbids it. Details, ownership and handoff: [orchestration](references/orchestration.md).

| # | Condition | Orchestrator |
| --- | --- | --- |
| 1 | L3 consequences | coding-team |
| 2 | Architecture conflict, or user asks for critique/consensus | coding-team |
| 3 | Several interface contracts, schemas or APIs change | prefer coding-team |
| 4 | Several independent problems to investigate | DPA (investigation only), then re-route |
| 5 | Plan exists, scope clear, sequential review suffices | SDD |
| 6 | Small, low-impact (L0 or bounded L1) | No coding-team claim (Leader implements L0; L1 delegates implementation) |

File count alone is never the criterion. Without Superpowers in the session, rows 4-5 go to coding-team AUTO. To apply the table to classified facts, run `python <skill dir>/scripts/coding_team.py orchestrator route --input FACTS.json`. Routing is ADVISORY: say the choice in one line and report it in the final answer or ledger. When coding-team takes a task, run `orchestrator status`, then `orchestrator claim`; keep the returned token in context only.

## Levels

| Level | Meaning | Action |
| --- | --- | --- |
| **L0** | Routine explanation, obvious reversible local edit | Leader works directly; no team, plan or ledger. |
| **L1** | Bounded bug or feature | Delegate implementation with a checklist via the [executor priorities](references/cli-workers.md#executor-priorities). Leader coordinates and verifies acceptance, and implements only in SOLO mode. Claim coding-team on user request or when the routing table selects coding-team (for example, a plan exists -> SDD/coding-team per rows 4-5). Row 6 covers unmatched L1 without a claim. |
| **L2** | Cross-module work, unclear root cause, interface risk | Concise plan; delegate useful investigation, implementation or review. Read [workflow](references/workflow.md). |
| **L3** | Meaningful security, integrity, production or irreversible consequences | Independent review before the affected operation, a `ct-security` report, validation and recovery. Read workflow and [quality guidance](references/quality-safety.md). |

Level alone neither requires FULL_TEAM nor grants external authority or a new approval gate. Ask only for a missing decision or permission.

## Modes

- **AUTO**, default: the smallest useful team; no unanimous plan gate.
- **SOLO**: do not delegate; verify directly and disclose missing independence.
- **PLAN_ONLY**: investigate and plan without implementation.
- **REVIEW_ONLY**: inspect and check without fixing.
- **FULL_TEAM**: Architect, Developer and independent QA representatives and the plan gate below.
- **STRICT_MODEL**: honor exact pins and configured selections without substitution; read [model routing](references/model-routing.md).
- **USER_APPROVAL_REQUIRED**: wait for the user's plan approval.

Do not change modes to evade a gate or stopping condition.

## Chat controls

Use Coding Team when the host makes the skill available and the task calls for this workflow. The app manages skill availability. For a direct chat control, call [`scripts/coding_team.py`](scripts/coding_team.py) with `command` and the complete user command. For `/coding-team status`, use the [full status report](references/control-policy.md#worker-status-report) with the CLI worker settings and the capabilities of each agent role. `/coding-team help` lists the available commands. Handle worker opt-in only on a direct user request. [Chat controls](references/control-policy.md)

When a direct `/coding-team dot on` or `/coding-team all on` returns Dot enabled, open the [Dot worker picker](references/control-policy.md#dot-worker-picker) before starting fresh Dot work. `/coding-team dot select agent` opens the picker while Dot is enabled. For a `DOT_ROOM_BUSY` result from any of these commands, use the same guide's conflict prompt. At each model or effort step, post the numbered list in chat, open the native picker as the last visible action, and wait for a picker reply or a number in chat. If either setting is missing, keep waiting without a skip option or deadline until the user chooses or turns Dot off. A complete saved pair stays active during optional changes.

## Roles and delegation

Choose the role and scope first, then follow the [executor priorities](references/cli-workers.md#executor-priorities). The Leader handles coordination, Specs, Plans and acceptance. Delegate substantial work when the worker's tools, model, quota and workspace fit. On a supported Leader with Dot enabled, use Dot first for every eligible assignment. Otherwise use the guide's priorities for implementation, verification, diagnosis and independent review, including native fallbacks. Preserve independence and any required gate when changing executors.

Before each dispatch or follow-up, tell the user the role ID, executor, requested model, reasoning effort and assignment. A batch can use one update with an entry per worker. Before replacing an intended external worker, explain why that route is unavailable and name the replacement's requested settings. Follow [dispatch reporting](references/model-routing.md#dispatch-reporting).

For a sequence of distinct work items, show and maintain a [user-visible checklist](references/workflow.md#visible-progress). Update it as milestones finish or become blocked.

Use a [Dot batch](references/cli-workers.md#dot-worker) for one to six bounded, independent assignments. Give each item a role, objective, acceptance criteria, and exact write scope. Name the relevant read files and explicit directories, or use `read_roots: ["."]` for an audit of the entire tracked repository. Multiple independent read-only workers may share this scope. Assign writes that conflict with another item's read scope in a separate batch. Ask for file and line evidence, checks actually run, and any missing inputs that block the work. Dispatch dependent work separately. Check the current chat's setting and runtime eligibility before dispatch, then verify each result and the actual workspace changes before acknowledgment. Dot's file restrictions and coordination rules are ADVISORY. Task names and model metadata supply no approval for a gate.

For a correction within the same assignment scope, [follow up with the existing Dot worker](references/cli-workers.md#follow-up) after acknowledging the previous run and confirming its snapshot. Keep independent review requirements when choosing a reviewer. A follow-up preserves the original worker's context and needs its own verification and acknowledgment.
For a CLI provider with per-turn model selection, inspect the current catalog and select an eligible model under the [worker model policy](references/worker-model-policy.json). Choose family and effort by difficulty and raise either after a failed repair when it would help. Fresh Dot batches use the saved model and effort selected by the user.

Workers without terminal access report the checks to run. The Leader or a worker with an appropriate shell runs them. Keep a managed turn's worktree reserved through verification and acknowledgment. Use independent authorized worktrees for simultaneous managed turns and sequence any dependencies or shared-file writes. [External CLI workers](references/cli-workers.md#workspace-scope-and-parallel-work)

| Role | Purpose | Ledger role |
| --- | --- | --- |
| `ct-architect` | Read-only design, interfaces, file-ownership matrix | Architect |
| `ct-researcher` | One bounded code/docs/root-cause question, read-only | - |
| `ct-developer` | Implements assigned files, optional `focus` | Developer |
| `ct-test-engineer` | Writes and runs tests, incl. browser E2E | - |
| `ct-reviewer` / `ct-reviewer-verify` | Independent QA: read-only review / review that runs checks | QA |
| `ct-security` | Security, performance, concurrency on an exact snapshot; required at L3 | - |

Before dispatch, read [agent contracts](references/agent-contracts.md), [model routing](references/model-routing.md) and [numeric defaults](references/governance-defaults.json). Tiers: default tiers come from the installed `platforms/<platform>.json`; Leader may raise or lower them. Guarantees: report ENFORCED/ADVISORY honestly; never present ADVISORY as a guarantee.

**No nested delegation.** Workers never dispatch, spawn or define agents, including through a shell. The designated Dot coordinator is the sole exception and dispatches one layer of internal Dot workers. Dot must only coordinate. Each internal worker performs only its own item and returns its result to Dot. Use `max_subagents` for native runtime capacity, excluding Leader. Select external turns from independent work, authorized workspace capacity and provider availability. Give each file one writer, keep first reviews independent and route findings through Leader.

## Gates and disagreement

Read [debate governance](references/debate-governance.md) for full-team plan review, material disagreement or repair loops. FULL_TEAM, a selected full-team plan review or a user-required gate needs PASS **before covered implementation**: distinct Architect, Developer and QA representatives approving the same Spec/Plan pair, testable acceptance and no unresolved BLOCKER/MAJOR. Pending or stale approval means HOLD. Material changes invalidate affected approvals; votes, silence, replacement or Leader rebuttal never supply approval.

Before adopting a worker recommendation with material complexity, risk or disagreement, the Leader obtains [scoped independent review and agreement](references/debate-governance.md#worker-recommendations). Keep the affected decision pending if agreement remains unresolved. These reviews follow the task's existing mode and gates.

At L3, Gate 2 also requires a complete `ct-security` report bound to the same snapshot, checked by `ct-reviewer`, with no unresolved BLOCKER/MAJOR, unless a valid user exception is recorded.

Keep cumulative counters and findings across workers, retries and compaction; do not reset counters by renaming issues or changing executors. Use the [optional ledger](references/task-ledger.md) when context-only accounting is fragile; it validates records, not authority.

## Verify and finish

Preserve workspace changes. Verify the stable integrated result, including uncommitted and untracked files. If no eligible worker can take a substantial assignment, report the block and continue unaffected work. In user-selected SOLO, continue feasible authorized work where review requirements and gates permit. Self-review is never independent QA. Never fabricate participation, consensus, model metadata or results. Report actual checks, outcomes, effective models (or `unverified`) and limits in the user's language. Skill rules are behavioral guidance, not runtime locks.
