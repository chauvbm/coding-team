# Workflow and planning

Read for substantial implementation or replanning. Orchestrator choice and task ownership are in [orchestration](orchestration.md); model tiers and dispatch resolution are in [model routing](model-routing.md).

## Task baseline

Record only what the task needs: outcome, scope, acceptance criteria, assumptions, affected files, ownership, dependencies and verification. Add rollback details for stateful or impactful operations. Separate Spec and Plan artifacts help when requirements and acceptance need to be settled before planning implementation. A checklist or direct work is usually enough for a bounded task. For formal Spec or Plan work, follow [adaptive planning](adaptive-planning.md). Leader authors the artifacts and obtains current agreement from at least two distinct independent subagents per artifact. Leader approves within the authorized scope and architecture and asks for confirmation when a new scope or major architecture decision requires it. Spec approval precedes Plan drafting, and Plan approval precedes implementation. Record actual human authority to continue beyond default revision/repair checkpoints.

L0 needs no formal plan and stays with the Leader. L1 usually needs a checklist. Delegate L1 implementation according to the [executor priorities](cli-workers.md#executor-priorities), or implement directly in SOLO. Use Coding Team orchestration when requested or selected by the [routing table](orchestration.md#routing-table). L2 benefits from targeted delegation and a concise plan. L3 needs independent review of concrete risks and recovery, including a `ct-security` report for Gate 2. Level alone neither grants external authority nor requires additional user approval.

## Visible progress

When the work involves several distinct steps, publish an ordered checklist at the start. If an audit leads to several fixes, publish the repair checklist before starting those fixes. Name the concrete work items and include applicable review and verification milestones. If the current session exposes a user-visible task list, use it and update the same list in place with the host's controls. Otherwise post a Markdown checklist in chat and refresh it at meaningful milestones.

Keep the list current throughout the work. Identify the active item, mark an item complete when its acceptance checks pass, and leave items unchecked with the concrete blocker when needed. Reflect changes to the sequence or scope and show progress at meaningful transitions, including when work resumes after a handoff. Keep completed items visible. The checklist shows progress while any applicable approvals, ownership records and ledger evidence remain in force.

## Delegation selection

Confirm the required skills and agent tools are available in the current session. Use `orchestrator claim` when Coding Team owns coordination for the task. A standalone chat control ends after reporting or changing the requested setting.

The Leader coordinates work and handles small, quick tasks directly. Delegate substantial investigation, implementation, testing, review and repair to eligible workers unless the user explicitly selects SOLO. Choose a role for each assignment and follow the [executor priorities](cli-workers.md#executor-priorities).

- Use `ct-architect` for uncertain architecture, interfaces or root cause.
- Use `ct-developer` for a bounded implementation, or feasibility review before substantial work; name a `focus` for a specific expertise.
- Use `ct-reviewer` for behavioral coverage and independent review of the actual result; use `ct-reviewer-verify` when the review must run checks.
- Add `ct-researcher` for a bounded unresolved question, `ct-test-engineer` for separate behavioral or browser checks, and `ct-security` for security, performance or concurrency risk (required at L3). Several Developers can own separate modules; role count is not a staffing quota.
- Cover all three core review responsibilities when useful or the user requests FULL_TEAM. Name their representatives; this does not require filling capacity or unanimous votes from every worker.
- Run independent reads concurrently where useful. Sequence dependencies and shared-file writes.
- When requirements are ambiguous or materially risky, QA can derive acceptance cases before seeing the proposed solution. The Leader writes both artifacts and selects independent reviewers for each one. The revision cap from [governance defaults](governance-defaults.json) is level-based: L2/L3 allow `2 * revision_cycles[level]` across the task's Spec and Plan (covering both artifacts in one shared budget, since the ledger does not track artifacts separately), while L1 allows `1 * revision_cycles[level]`. Corrections after Spec submission consume that shared revision budget even before the initial Plan exists.
- For FULL_TEAM or a selected full-team plan review, use the [Consensus Gate and scoped approvals](debate-governance.md#consensus-gate-and-scoped-approvals): applicable current approvals and resolved material issues before implementation handoff. Pending or stale sign-offs keep affected implementation HOLD. Continuing evidence work or plan repair never supplies missing approval.
- Adaptive Spec/Plan review uses its selected independent reviewers and scoped findings; it does not by itself activate the three-core FULL_TEAM gate.

A role is not an obligatory additional agent for every coding task. A Developer's review before implementation does not replace independent review of their own code afterward.

## Work queue and integration

For an [external CLI turn](cli-workers.md), the Leader selects a role and requested model, records scope and baseline, and runs the assignment in the intended workspace. Hold writers until the worker has finished and the actual outcome has been verified. Follow the provider's continuation requirements when reusing the previous run ID for a correction.

For durable accounting across handoffs or compaction, see the [optional task ledger](task-ledger.md). Check its plan gate before implementation and its delivery readiness after independent integrated QA; a successful state write alone grants no approval. For code delivery, reconcile declared files with actual staged, unstaged, deleted and untracked changes before final verification (or compare the saved baseline without Git). Empty file coverage verifies no project files, even when a non-file task can pass.

Use `max_subagents` from [governance defaults](governance-defaults.json) for native dispatch, constrained by actual native capacity, active agents and user limits. Select CLI workers from providers enabled in the current chat and workspace. Start only ready work items with distinct objectives and safe scopes. Record ID, owner, dependencies, file ownership, snapshot, status and acceptance evidence. Gate dependent work on accepted inputs. Keep capacity for independent QA and sequence roles when capacity is smaller.

The Leader coordinates branch integration, assigns substantial interface repairs where needed, and identifies the resulting stable snapshot for `ct-test-engineer` and `ct-reviewer`. A reviewer can examine a stable independent portion while other work progresses. The verdict covers that snapshot and scope. Rerun affected checks after subsequent changes. The Leader assesses independent review and test evidence for the integrated result, runs any quick acceptance checks, and handles authorized commits and pushes.

## Scope and handoff

Inspect uncommitted and untracked files if Git is available. Preserve them in any review snapshot. If there is no Git repository, record the relevant file baseline without assuming a clean state.

Give each writer exclusive ownership of its assigned files. Before reassigning the work, stop or await the original writer, inspect partial output and transfer ownership explicitly. Run tests on a stable snapshot.

Choose isolation by purpose, never by role name, and state the choice and reason in the handoff:

- Verifying the current working tree, including uncommitted changes: use the current workspace.
- Verifying a committed snapshot: a separate worktree may be used.
- Several Developers: use a file-ownership matrix, or a separate worktree per Developer.

Static agent files never fix `isolation`. Isolate shared ports, caches, databases and fixtures too; separate directories alone do not isolate them. A worktree is not required for every task.

Technical choices within the user's request normally need no clarification. Ask when an unresolved product decision, missing acceptance criterion or authorization would materially change the outcome.

## Replanning and completion

Replan in response to evidence using the shared ledger in [debate governance](debate-governance.md). Re-review affected portions and dependent conclusions; cosmetic updates do not invalidate the entire plan. Explicitly confirm applicability when carrying an unchanged scope's approval to a new pair. Keep affected gated implementation HOLD until renewed applicable approvals exist.

Use the [checkpoint decision matrix](debate-governance.md) and its linked [numeric defaults](governance-defaults.json) for evidence transitions, cumulative repair/revision accounting, STOP_HOLD and applicable human continuation. Preserve all findings and totals; do not restart discussion or evade a stopping reason by changing roles or modes.

When review cannot run, report the unmet review condition honestly. Continue independent authorized work where possible, keeping implementation covered by a required gate on HOLD. Completion requires the requested result and an accurate account of checks and remaining limits; a consensus label alone is not evidence.
