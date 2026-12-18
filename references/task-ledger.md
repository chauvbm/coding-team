# Optional persistent task ledger

For the adaptive Spec + Plan lifecycle, keep the [planning record](adaptive-planning.md#planning-record) as well. This helper checks existing Plan and delivery responsibilities after a complete pair exists. Track Spec readiness and the applicable Spec and Plan approvals in the planning record. A selected Plan roster can use `gated: false` and nonempty `required_reviews`; `gated: true` retains the three-core FULL_TEAM contract. Material issue closure still requires the helper's QA evidence. Do not invent a placeholder Plan to represent a Spec-only stage or interpret this helper's PASS as permission to skip lifecycle conditions.

Use `scripts/task_ledger.py` for long, resumed, parallel or gated tasks. For an installed skill, use the absolute path to that helper. Numeric allowances come from [governance-defaults.json](governance-defaults.json). L2 and L3 share one revision counter for Spec and Plan with a cap of `2 * revision_cycles[level]`. L0 and L1 use the configured per-level allowance directly.

The ledger keeps the logical `Architect`, `Developer`, `QA` and `FinalQA` role names. They correspond to the `ct-architect`, `ct-developer` and `ct-reviewer` or `ct-reviewer-verify` roles. At L3, QA checks the `ct-security` report for Gate 2. The [orchestrator](orchestration.md) keeps its ownership record in `.coding-team/orchestration.json`. See [quality guidance](quality-safety.md).

Keep real task ledgers outside the public working tree, or under a deliberately ignored private location. They can contain conversation/evidence references and should not be committed with the skill. `operating_state: PAUSED` preserves a quota or user pause while blocking gate and delivery readiness until an authorized resume is recorded.

## Commands and results

```powershell
python scripts/task_ledger.py init --ledger .task/ledger.json --input baseline.json --reason "record task baseline"
python scripts/task_ledger.py update --ledger .task/ledger.json --input candidate.json --expected-revision 0 --reason "record independent review"
python scripts/task_ledger.py check --ledger .task/ledger.json
python scripts/task_ledger.py check --ledger .task/ledger.json --stage gate
```

`init` accepts a document without `revision` or `audit`. It refuses any existing ledger, including a corrupt one. For `update`, read the current document, preserve its helper-managed revision and audit unchanged, edit the intended fields and supply that document as the candidate. The expected revision prevents a stale writer from overwriting another update. The helper increments it and appends the audit event while holding the OS lock. Both initialization and strict updates validate the delivery declarations before saving, even without a review. An older ledger that declares itself or its lock remains readable as delivery HOLD; fix the declarations with a revision-checked update.

All mutating commands return exit 0 after a structurally valid record is saved, including records on HOLD. `check` returns 0 only for PASS at the selected `--stage gate|delivery` (default `delivery`), 1 for a valid HOLD at that stage, and 2 for malformed JSON, invalid schema, invalid paths or storage errors. Mutating commands return 2 for validation or storage errors. The CLI accepts UTF-8 JSON with an optional byte order mark. CLI JSON is ASCII-safe with Unicode escapes that decode to the original values. JSON output distinguishes `valid`, `revision`, `verification`, `gate`, `delivery`, `gate_blockers` and delivery `blockers`. Always run `check` before using the record as readiness evidence; a successful save is not permission to act. A caller-supplied `gate`, delivery claim or `operating_state: PASS` cannot supply approvals.

`gate` checks current required plan/scope approvals and material findings; `delivery` additionally requires the baseline's verification evidence for every scope. AUTO tasks may leave `required_reviews` empty. Gated tasks must name Architect, Developer and QA with three distinct identities in each scope. Invalid initial assignments are rejected rather than saved; a valid transfer that makes effective representatives collide leaves readiness HOLD. Distinct labels do not establish independence; the coordinator must check actual identities and authorship. The same QA can perform FinalQA. A successful plan gate does not replace final verification.

## Completion and outstanding final verdicts

Delivery additionally requires every required work item to be DONE or validly cancelled. Missing `required` means true for legacy items. PENDING/ACTIVE required work holds delivery even when FinalQA approved; it does not block the plan gate. IDs cannot be removed on update and a required item cannot become optional. New audit events retain work-item snapshots, including cancellation claims.

New or changed CANCELLED items, including optional items, need `cancellation` with nonempty `reason`, `authority`, current `spec`/`plan`/`snapshot`, and boolean `acceptance_unchanged`. Record acceptance-changing cancellations in an update with a fresh Spec/Plan/snapshot tuple and revised acceptance criteria. Relabeling the tuple or only reordering, duplicating or reformatting criteria does not count. Obtain affected reviews again. Legacy required cancelled items without current evidence keep delivery on HOLD and can be repaired through normal update. These are caller-authored scope/authority claims, not authenticated human permission or proof that an actual writer stopped.

For each scope, an unresolved FinalQA or SelfCheck rejection remains an obligation across Spec/Plan/snapshot changes, even when no issue was recorded. The originator or the valid controlled successor must append a direct, current approval in the same role and scope, bound to the declared content. Another reviewer's general approval cannot clear it. At rollover the helper rechecks the outgoing baseline's declared files and records which rejections still need confirmation. If the files changed after an approval or cannot be read, that approval cannot discharge the outgoing rejection. An applicable approval still bound to the outgoing files keeps the rejection resolved. A stale imported review remains historical. Legacy reviews with unknown recording order remain inapplicable to a baseline first introduced by a managed rollover. A chronological outgoing checkpoint can preserve a rejection whose append record is missing. Approval and transfer authority require separate evidence, and a prior settlement still applies. For legacy history without a rollover checkpoint, append provenance can distinguish a matching rejection from a stale import. An explicit valid policy for the exact tuple identifies the applicable final role even if its historical writer or recovery record is damaged. A missing policy defaults to independent FinalQA only when the legacy baseline is fully formed. If the policy is unknown or conflicting, the helper retains plausible dissent. For unversioned legacy history, the helper excludes a rejection from readiness and later checkpoints when prior policy establishes a different final role for its tuple. Original checkpoints and reviews remain unchanged.

An old approval's binding records the files and work declarations at review time. If the actual outgoing observation cannot be reconstructed, a plausible rejection remains on HOLD even if today's files match the old binding. A trustworthy outgoing checkpoint can show settlement, including for an applicable legacy direct approval at the original unmanaged tuple. A later empty checkpoint cannot show settlement of an inherited duty whose original role or context may have hidden it from the old helper. With no declared files, an exact final outgoing approval append with the matching explicit empty file/work binding can show that no intervening declaration change occurred. A versioned checkpoint records the helper's decision about outstanding dissent at rollover. That decision still applies if a later baseline has the same tuple as an old rejection whose original baseline was incomplete. Verified settlements remain closed during later legacy replay. An applicable direct reassessment on the current tuple can clear a recovered duty. Existing material-issue closure requirements and the currently selected verification policy remain separate and mandatory.

A proven controlled handoff follows **only** a still-outstanding FinalQA or SelfCheck rejection across rollovers that carry that obligation. The helper requires an audited appointment at its original tuple and proof of the matching original deadline and used recovery attempt before the first rollover. The same predecessor, successor, role, scope, recovery key and attempt are retained; no new transfer or deadline is created. The successor must append a direct approval for the current tuple and declared content, with the original `verified_at` cutoff and writer checks still in force. An earlier approval, a different role/scope, a late verification or stale content does not discharge the duty. An ambiguous or unproved prior appointment cannot authorize a carried successor. A completed obligation is not carried into a later snapshot, and this rule does not carry Plan or material-issue transfer authority forward.

The outgoing revision must identify one authorized appointment, including any applicable legacy competitors. Later ineligibility does not resolve ambiguity at the original handoff. If a uniquely appointed successor joins the writer set in an audited revision, the independent original reviewer can append a current reassessment of the outstanding rejection.

After a Spec/Plan/snapshot rollover, an existing acceptance-changing cancellation is stale until explicitly re-attested. In `update`, set only its cancellation `spec`, `plan`, and `snapshot` to the new baseline tuple. Do this in the rollover transaction or a later update. Keep the work and original decision, reason, authority, and meaningful acceptance criteria unchanged. The audit must show that the original decision accompanied a genuine acceptance revision and was retained through the rollover. Obtain current applicable reviews and final verification before delivery. When acceptance changes again, record a new decision under the ordinary cancellation rules.

Use `update` to reaffirm a cancellation with `acceptance_unchanged: true` after the baseline tuple changes. Record the current tuple and the applicable reason and authority.

## Final evidence and actual file freshness

New current `FinalQA` and `SelfCheck` entries and current direct approvals naming a material issue in the same scope receive helper-managed `freshness` when recorded through `init`, `update` or `record-review`. The helper hashes the actual bytes of every explicitly declared `work_items[].files` path plus optional top-level `delivery_files`, including dirty and untracked files. `delivery_files: ["report.txt"]` covers file deliverables that have no work item. Paths are portable relative paths inside the project; symlinks, Windows junction/reparse paths (including ancestors), escapes, directories, the ledger itself and its lock are not valid delivered files. On Windows, native lookup and file IDs also exclude existing hard links to either store file. Uncreated store names are reserved in advance: Win32 ordinal comparison and the nearest existing directory's case-sensitivity flag (`FileCaseSensitiveInfo`) handle spelling differences without inventing an alias in a case-sensitive directory. These checks do not lock the deliverable filesystem against external changes. The helper does not enumerate Git, the project tree or a drive. A missing declared file has an explicit null hash, allowing review of an intentional deletion. An unreadable or newly unsafe file makes delivery HOLD.

Each declared file binding includes `type` (`regular` or `missing`) and `executable_bits`: the POSIX mode mask `0o111`, or null on platforms without POSIX executable permissions and for missing files. Other permission bits, ACLs and extended attributes are outside this binding. Special files and directories are unsupported. `check` recomputes hashes and this metadata even if the ledger and baseline snapshot label have not changed. Changed bytes or executable bits invalidate final evidence and require a newly recorded direct review. Older byte-only bindings remain readable as HOLD; verify again with `record-review` to capture metadata without rewriting history.

The binding also identifies the declared work frontier: work IDs, owners, required flags and file lists. Adding work or changing ownership/files invalidates earlier final evidence. Work status and cancellation metadata are excluded from that binding, so an ACTIVE item can become DONE without another review when its content and frontier are identical. Required completion and cancellation checks still apply separately. The Plan gate retains its existing version/snapshot semantics. For delivery, the effective closer's latest issue-specific QA approval and all applicable issue confirmations (including controlled successors) must also match the current binding. A generic final approval does not refresh them. Reverify the declared state and record new matching direct issue reviews, respecting applicable deadlines; no historical edits are needed.

An empty work/file declaration receives an explicit empty binding and can represent a non-file task; **it provides no declared file coverage**. Declare actual delivered files when file coverage is needed. Hashing proves only that those declared bytes match what the helper observed while recording evidence; it does not establish that the reviewer actually inspected them, authenticate the evidence, discover omitted deliverables or prevent concurrent writers from changing files after a check. Stop/await writers and check immediately before delivery.

Readiness output includes `file_coverage`: `scope: declared_files_only`, a unique declared-file count, `status` EMPTY/OBSERVED/UNAVAILABLE, a POSIX-executable-bit support flag and a coverage notice. On Windows, declarations observed to be the same existing file count once by native file identity; distinct case-sensitive files count separately. Missing files or unavailable identities are counted by normalized declaration path. This does not change the paths in review bindings or the ACTIVE ownership rules. OBSERVED means the declared filesystem state was read, including explicit missing-file states; review acceptance and delivery readiness are checked separately. EMPTY can still accompany a valid non-file-task PASS. UNAVAILABLE accompanies delivery HOLD when declared state cannot be checked.

If a previously valid file declaration no longer points to a usable file, normal `update` can replace or remove the declaration within the existing scope and cancellation rules. The helper checks the old document structurally and validates the replacement declarations against the filesystem. Reconcile them with the actual deliverables and reverify the corrected paths before delivery.

To record a failure while files cannot be read or the declarations have become unsafe, use `record-review` or an `update` that only appends current, directly verified `REJECTED` FinalQA or SelfCheck verdicts with specific evidence. When no binding can be observed, the helper retains the rejection and its evidence. Earlier reviews remain intact and delivery stays HOLD. Once the file declarations are repaired, the applicable reviewer or valid successor must record a current, bound approval.

Before final code verification, the coordinator must reconcile work/file declarations with the actual delivered changes, including staged, unstaged, deleted and untracked files. Use Git status/diffs when available, or compare the saved baseline in a non-Git workspace. Include relevant generated deliverables; explain excluded unrelated changes without claiming they were verified. The helper does not perform this reconciliation or scan Git automatically.

Callers cannot supply or reuse a `freshness` field on a new review, and existing review history cannot be edited to add one. Stale Spec/Plan/snapshot reviews remain historical without a new content binding. Legacy final and material-issue reviews missing bindings remain readable and return valid delivery HOLD, with `record-review` as the repair route after directly verifying the declared files. Do not rewrite historical evidence or initialize a replacement ledger.

## Resume a stopped task with a recorded claim

Generic `update` cannot change STOP_HOLD or PAUSED to another operating state, including changing STOP_HOLD to PAUSED. Record changed conditions and the existing human authority with a dedicated transaction:

```text
python scripts/task_ledger.py resume --ledger .task/ledger.json --input resume.json --expected-revision N --reason "record verified conditions for resuming"
```

```json
{
  "stop_ref": "r4",
  "prior_cause": "exact reason recorded when the task stopped",
  "changed_condition": "what changed so the recorded cause can be addressed",
  "evidence": "specific observation or saved result supporting the change",
  "authority": {"source": "actual user instruction reference checked by coordinator", "scope": "example-task"}
}
```

`stop_ref` identifies the original audit event entering the current uninterrupted stopped interval. Subsequent same-state budget, issue or review records do not replace that reference or cause; `prior_cause` must match its reason. For legacy history without recorded operating states, use `legacy:N`, where N is the last revision before the uninterrupted recorded stopped states (or the current revision if none records state), and explicitly supply the reconstructed prior cause from saved evidence. That legacy cause is caller-authored because the helper cannot recover an absent historical cause.

PAUSED additionally requires `"quota_ready": true` in the input. This records a claim, not quota telemetry. The coordinator must observe actual quota replenishment and actual user authorization before using the command; a generic continuation instruction is insufficient while quota remains at the user's pause threshold. STOP_HOLD may omit this field. Unknown fields, missing evidence, a wrong stop reference/cause, mismatched authority scope or stale CAS revision reject the write.

The transaction changes only the operating state to ACTIVE, increments the revision and appends the complete resume claim with the prior state to the audit. Counters, findings, reviews, reservations, original deadlines and earlier audit entries remain intact. A failure before replacement preserves the stopped ledger. Resume supplies no approval, waiver, new allowance or external permission; remaining blockers still produce HOLD. The helper validates recorded claim structure and references only, and `authority_claims_verified` remains false.

## Repair legacy duplicate assignments

The earlier distinct-identity release rejected pre-existing gated ledgers whose core representatives shared an identity, preventing ordinary resume. Such structurally valid records can now be read and checked as HOLD; new `init` still refuses duplicate assignments. Normal updates cannot erase their responsibilities. Use the explicit narrow migration:

```text
python scripts/task_ledger.py repair-responsibilities --ledger .task/ledger.json --input corrected-reviewers.json --expected-revision N --reason "correct legacy duplicate assignments" --backup .task/ledger-before-repair.json
```

The input contains only `spec`, `plan`, `snapshot`, and `required_reviews`. Supply a fresh version/snapshot and the same role/scope responsibilities, correcting reviewer identities while retaining other assignment metadata. This command applies only when the old gated baseline has duplicate core identities and the new assignments are distinct. Other baseline fields, authority, counters, findings, reviews, transfers and old audit entries are retained. New current approvals are required; historical approvals are not copied. Effective transfer collisions can still keep the repaired record HOLD.

The helper checks CAS and transitions under the ledger lock, then creates the backup exclusively. It requests POSIX mode `0600` at creation, subject to umask. Windows access follows the file's ACL. The helper preserves the exact original bytes, fsyncs the backup, then atomically replaces the ledger. If replacement fails, the original ledger and completed backup remain available. Check the current revision and use a fresh backup filename if the migration still needs to run. The backup is protected from overwrite by this command, not an OS immutable file. Missing/corrupt schema or non-identity violations are not silently repaired. `authority_claims_verified` remains false.

## Verification policy and SOLO records

`baseline.verification` is `independent_final_qa` or `self_check`. Missing fields retain the original `independent_final_qa` behavior for existing ledgers. That policy requires current directly verified `FinalQA` evidence from outside the writer set, as before.

Choose `self_check` when initializing an ungated SOLO or directly verified task with no required review responsibilities and no applicable independent-review requirement. The helper accepts this policy only when `gated` is false and `required_reviews` is empty; it cannot authenticate whether the human or host actually required independence. Record the check through `record-review` with role `SelfCheck`, the current Spec/Plan/snapshot, scope, explicit verdict, nonempty evidence and `directly_verified: true`. The writer may supply this evidence. Current direct approval is required for every scope; stale, blind or latest current rejected checks leave delivery HOLD. Output reports `verification: self_check`, never independent QA. FinalQA entries cannot silently replace an absent SelfCheck record.

An independent policy, including the legacy missing-field default, cannot be downgraded on update. Self-check policy may be upgraded to independent QA with a fresh baseline version; old self-check evidence then cannot satisfy delivery. Required gates and review responsibilities remain monotonic. Choosing self-check cannot close an existing material issue: its issue-specific independent QA closure and originator confirmations still apply. Ledger records cannot supply authority to remove an external review requirement.

## Small updates without rewriting the ledger

Prefer these commands for routine records. Each reads the current ledger under its OS lock, applies only the requested change, and uses the same schema, transition, readiness and atomic-write checks as `update`. The caller supplies no audit or full candidate document. Every command requires `--expected-revision` and `--reason`; use the returned `revision` for the next operation. A stale revision is rejected without changing the file. The following commands are alternatives; replace `N` with the actual integer revision, not a shell variable.

```text
python scripts/task_ledger.py record-review --ledger .task/ledger.json --input review.json --expected-revision N --reason "record current QA evidence"
python scripts/task_ledger.py add-issue --ledger .task/ledger.json --input issue.json --expected-revision N --reason "record reproduced defect"
python scripts/task_ledger.py update-issue --ledger .task/ledger.json --input issue-change.json --expected-revision N --reason "record reassessment"
python scripts/task_ledger.py consume-budget --ledger .task/ledger.json --counter repairs --phase reserve --expected-revision N --reason "reserve next repair batch"
```

- `record-review` appends one complete review object using the schema below; IDs remain unique and past verdicts cannot be edited. Optional `verified_at` is accepted. Versions are explicit, never silently filled from the current baseline: a stale approval saves as historical evidence but cannot satisfy readiness.
- `add-issue` appends one issue object from the schema below, initially OPEN or CONTESTED. It can record a named finding even when an unchanged file declaration now points to a directory or is otherwise unsafe. It does not change declarations or record verification; unreadable or unsafe delivered state still holds delivery. Repair the declaration and record fresh applicable review evidence before delivery. `closed_by` is supplied later through `update-issue`, which retains its existing path checks.
- `update-issue` accepts `{"id":"bug1","status":"RESOLVED","closed_by":"qa1"}`. Its optional `append_aliases` and `append_originators` arrays add attribution. A new originator listed in `baseline.writers` requires an explicit role other than `QA` or `FinalQA`. A supplied role must be a nonempty string. The same checks apply to `init`, `update` and `add-issue`. Recording RESOLVED leaves readiness on HOLD until the review and confirmation requirements are met.
- For an existing writer originator with no role field, `update-issue` accepts `{"id":"bug1","clarify_originator_role":{"index":0,"reviewer":"developer-identity","role":"Developer"}}`. The index is zero-based and the reviewer must match the recorded entry. Use `--reason` to cite the evidence for the original role. The helper appends the clarification and evidence to the audit without rewriting the original attribution. A clarification can confirm a uniquely inferred role and rejects a conflicting one. Current direct confirmation and independent closure are still required.
- `consume-budget` increments cumulative counters. `--counter` is `revisions`, `repairs`, `diagnostics`, `recovery_total`, `defects` or `recoveries`. The last two require a stable `--key`; other counters forbid it. Positive integer `--amount` defaults to 1. `--phase reserve` increases only reserved, `--phase use` only used, and `--phase both` (default) increases both. Use cannot exceed reservation. Reserve before dispatch, then record use; retain reservations on cancellation. A `recoveries` increment also increases `recovery_total` in the same transaction. Do not separately increment the total for that same attempt. A per-defect repair and its task-wide repair batch remain separate records because one batch may address several defects.

Unknown input fields and invalid payloads are rejected without a write. These convenience commands do not authenticate review claims or grant continuation: consumption beyond an allowance can be recorded, but the usual readiness HOLD still applies. For baseline changes, work-item ownership, transfers or continuation records, use the full-document `update`; narrow commands cannot rewrite these fields. Audit storage remains cumulative inside the ledger; these operations reduce caller reconstruction, not audit growth.

## Small schema

The initial document below deliberately has no approvals and therefore produces delivery HOLD. Replace the project root with the actual existing project directory.

```json
{
  "schema_version": 1,
  "task_id": "example-task",
  "project_root": "/path/to/existing/project",
  "operating_state": "ACTIVE",
  "baseline": {
    "level": "L2",
    "spec": "s1",
    "plan": "p1",
    "snapshot": "identified-stable-tree",
    "gated": false,
    "verification": "independent_final_qa",
    "scopes": ["all"],
    "acceptance": ["Describe observable behavior and verification"],
    "writers": ["developer-identity"],
    "required_reviews": []
  },
  "counters": {
    "revisions": {"reserved": 0, "used": 0},
    "repairs": {"reserved": 0, "used": 0},
    "diagnostics": {"reserved": 0, "used": 0},
    "recovery_total": {"reserved": 0, "used": 0},
    "defects": {},
    "recoveries": {}
  },
  "issues": [],
  "reviews": [],
  "transfers": [],
  "review_deadlines": {},
  "work_items": [],
  "continuation": null
}
```

- Required review: `{"role":"QA","reviewer":"qa-identity","scope":"all"}`. A gated scope also needs Architect and Developer entries, each represented by a different identity. Controlled transfer cannot merge these effective representatives into one person.
- Review: `{"id":"qa1","reviewer":"qa-identity","role":"FinalQA","scope":"all","spec":"s1","plan":"p1","snapshot":"identified-stable-tree","verdict":"APPROVED","evidence":"specific check/result reference","directly_verified":true,"issues":[]}`. Use `QA` for a plan approval, `FinalQA` for final integrated verification. Rejection uses `REJECTED`. Review IDs are unique; append subsequent verdicts instead of rewriting old ones. The latest applicable verdict controls each responsibility. QA and FinalQA must be outside the recorded writer set; their independence is conservatively task-wide. Architect and Developer may accept the design and later implement it. An original Developer finding may receive their own attributed confirmation after repair, but material closure additionally requires a current independent QA/FinalQA review listing the issue.
- Issue: `{"id":"bug1","aliases":[],"originators":[{"reviewer":"qa-identity","statement":"original failure and dissent"}],"scope":"all","severity":"MAJOR","status":"OPEN","closure_criteria":"specific repair evidence required"}`. Severity is BLOCKER, MAJOR, MINOR or SUGGESTION; status is OPEN, CONTESTED or RESOLVED. Resolution adds `closed_by` naming a current review explicitly listing this issue. Every original dissenter must directly confirm closure, or have a valid successor do so. An APPROVED summary without those confirmations cannot hide a material issue.
- Work item: `{"id":"work1","owner":"developer-identity","status":"ACTIVE","files":["src/example.py"]}`. Other statuses are PENDING, DONE and CANCELLED. Owners of files must be retained in `baseline.writers`. Ownership names explicit files, with one active work item per normalized path. Absolute paths, drive-relative paths, parent traversal, wildcard paths, directories and symlink escapes are rejected. Ownership checks do not acquire filesystem write locks; the coordinator must stop/await a writer before transfer.
- Counter maps `defects` and `recoveries` map stable defect/role-or-operation IDs to the same `{reserved,used}` shape. Both values are cumulative and never decrease; `used` cannot exceed `reserved`. Reserve before dispatch. Cancellation retains its reservation. The total recovery counters must cover all individual recovery counters. The helper cannot observe whether a dispatch was omitted from the record.

The task identity, root, level, writer attribution, existing scopes, required gate, independent-verification requirement and existing review responsibilities cannot be reset through updates. Reviews and transfers are append-only. Issues cannot be deleted, and original statements, aliases, severity, scope and closure criteria are preserved. Use a new issue for a distinct cause. A changed baseline requires a fresh Spec/Plan/snapshot tuple. Complete historical tuples cannot be reused, even when historical writer or review context is missing or malformed. Incomplete legacy audit baselines are kept unchanged and do not prevent a rollover to a fresh tuple; they do not establish that an uncertain rejection was settled. A current explicit review entry can confirm applicability at the new tuple. The helper conservatively invalidates all tuple-bound approvals when that tuple changes; it does not infer cosmetic equivalence.

A material issue's historical `closed_by` approval is insufficient if that closer subsequently rejects the issue. The latest applicable issue-specific verdict must accept it for the closer, every original originator and every reviewer who records a current issue rejection. Responsibilities are distinguished by reviewer and role; an approval in another role does not erase dissent. A valid scoped successor may supply the former reviewer's reassessment, while all original verdicts remain recorded. If a resolved issue is reopened as `OPEN` or `CONTESTED`, record the new evidence and reopen it in its own revision before recording the issue-specific closer and confirmations. A subsequent `RESOLVED` state must name a new `closed_by` review, and confirmations already in history when it reopened do not count.

If a nonwriter originator or a legacy writer originator has no explicit role, a material issue can resolve only when current, applicable reviews naming that exact issue and scope identify one role for the originator or their valid current scoped successor. Role inference applies the same eligibility to approvals and rejections. QA or FinalQA evidence used for inference requires a reviewer outside the writer set. Missing or conflicting role evidence stays HOLD. A Developer who wrote the changes may confirm their own finding as Developer. A separate QA or FinalQA reviewer outside the writer set must still close it. Every recorded issue-specific rejection remains a separate reviewer/role obligation even if the originator's role is later corrected.

A successor's approval or rejection can identify the original role only if the transfer and used attempt were already recorded when the review was appended and `verified_at` meets the original deadline. This rule also determines whether an omitted role is eligible for audit repair.

Persisted malformed roles stay readable but report HOLD. Use `repair-originator-role` only for a malformed role or an omitted role that cannot be uniquely resolved from issue-specific evidence:

```text
python scripts/task_ledger.py repair-originator-role --ledger .task/ledger.json --input originator-role.json --expected-revision N --reason "record verified original role"
```

`originator-role.json` contains only `{"id":"bug1","originator_index":0,"role":"Developer","evidence":"original assignment or finding reference"}`. The index is zero-based within that issue's append-only `originators` array. The command keeps the original originator, statement, role field (even if malformed), and all reviews unchanged. The correction and evidence are appended to the audit once for that index and cannot override a valid explicit role, an already unambiguous omitted role, or an earlier correction. A correction identifies the role but supplies no approval; current direct issue-specific confirmation, independent closure, and applicable content bindings are still required. The coordinator must verify the cited original role.

Audit entries preserve baseline, counter and issue-disposition history along with the reason and timestamp. The helper records which review and transfer IDs were appended at each revision; callers cannot supply or change that ordering. Legacy records stay readable without a history rewrite. Audit ordering uses array positions and preserves older equivalent JSON revision values such as `1.0`. The helper writes new revisions as integers. If the order of a legacy successor's review and a transfer or issue reopening cannot be proved, append fresh evidence rather than backdating or editing a review. The audit lives inside the same JSON document as current state. The shared storage helper holds a local OS lock and syncs the temporary file before atomic replacement. A failure before replacement preserves the previous file and releases the lock. Direct file modification can bypass the CLI.

## Controlled reviewer responsibility transfer

Preserve the original required reviewer and append a scoped transfer; do not edit their rejection or appoint a replacement by changing the required-review entry. Example:

```json
{
  "id": "replacement1",
  "role": "QA",
  "scope": "all",
  "from": "original-reviewer",
  "to": "independent-successor",
  "reason": "Recorded concrete reason the predecessor is unavailable",
  "unavailable": true,
  "spec": "s1",
  "plan": "p1",
  "snapshot": "identified-stable-tree",
  "recovery_key": "QA/all",
  "attempt": 1
}
```

Record the reserved/used recovery attempt under `counters.recoveries["QA/all"]` and in the totals. One attempt cannot appoint multiple successors. Current numeric recovery allowances still apply; continuation for repair does not extend recovery. The successor must be outside the writer set and append their own current, directly verified verdict with specific evidence and the inherited issue IDs. Missing, blind, stale, self-reviewing or over-budget replacement does not supply approval. Original dissent and review history remain visible after valid closure. Unavailable acceptance stays HOLD until reassessment actually occurs. The helper validates recorded relationships; the coordinator must verify actual independence, unavailability and evidence.

Before dispatch, declare the original deadline under the same recovery key, for example `review_deadlines["QA/all"] = {"reviewer":"original-reviewer","role":"QA","scope":"all","at":"2026-10-31T10:01:00+00:00"}`. That entry cannot be renewed, removed or reassigned on update. A valid transfer must match its original reviewer, role and scope. The successor's review must be appended in the revision that records the exact scoped transfer or in a later revision. The used recovery attempt and original deadline must already be recorded by the revision that appends the review. An earlier review cannot count, even with the right reviewer, role, scope and snapshot; appending missing authorization afterward does not make it applicable. The new review must include a timezone-aware `verified_at` timestamp at or before the original deadline; missing or late verification leaves HOLD. A replacement never starts a fresh deadline. These timestamps establish a recorded relationship only: the helper does not prove when a review actually happened, enforce a running timer or authenticate clock claims.

Chained replacements for the same role/scope are unsupported and rejected as invalid records. A successor cannot appoint a further successor under a different recovery key to obtain a fresh allowance or deadline. Keep the original responsibility, recorded recovery history and deadline; if the permitted replacement cannot provide acceptance, retain HOLD.

## Authority and native enforcement boundary

An optional continuation claim has `source`, `scope` and boolean `repair_extension`. Set `scope` to the exact task ID for a repair/revision extension claim to apply. A scoped claim can record the user's existing authority for necessary repair/revision beyond checkpoints. It does not waive a gate, extend diagnostic/recovery allowances, authenticate a human message or grant external permissions. Output always reports `authority_claims_verified: false`.

All review, writer, snapshot, evidence and authority data is caller-authored. A valid or PASS document establishes internal consistency of those claims, not their truth. The coordinator must compare the claim with the actual human conversation and directly verified source/test evidence. Native tools, platform permissions and actual user authorization remain authoritative. There are no external-platform hooks or automatic human-identity checks. Corrupt or missing history requires reconstruction from saved evidence or HOLD; never initialize a replacement to assume zero history.
