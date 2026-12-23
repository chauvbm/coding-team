# External CLI workers

On Windows, a Claude Code Leader can dispatch **Antigravity CLI (`agy`)** and **Codex CLI (`codex`)**. A Codex desktop Leader can dispatch **Antigravity CLI (`agy`)** or use **Dot (`dot`)** through the installed Codex CLI's `/dot` interface. An Antigravity Leader delegates through its native agent tools. The adapters use the installed executables and their current sign-in and permissions. The Leader owns assignments, integration and verification. [Antigravity headless mode](https://antigravity.google/docs/cli/headless/) · [Codex non-interactive mode](https://developers.openai.com/codex/noninteractive)

## Executor priorities

Choose the role and scope before choosing a worker. When the Leader is the Codex desktop app on Windows and Dot is ON for the current chat and workspace, use [Dot](#dot-worker) first for each eligible delegated assignment. This includes investigation, implementation, review, repair and terminal, browser or desktop UI checks when the internal worker has the required tools and authorization. Keep user-selected modes, exact model pins, role boundaries, independent reviews and gates in force.

Check `/coding-team status` before [inspecting Dot](#inspect-and-dispatch). Executable discovery leaves account, room and tool access unverified. Follow [dispatch reporting](model-routing.md#dispatch-reporting) for any external assignment or fallback. Confirm the worktree is free before reassigning its work. Keep the reservation and reconcile the original run when delivery or completion is uncertain.

When Dot is off, unsupported, unavailable or ineligible, apply the priorities below. Use the Leader for coordination, Specs, Plans and acceptance. These priorities are ADVISORY and depend on the provider's tools, model, quota and permissions.

| Work | Executor | Model guidance (choose from `inspect`) |
| --- | --- | --- |
| Implementation from L1 up, including visual UI work and relevant checks | Agy | Use an economical eligible family (for example Gemini Hydrogen) at high or xhigh, or a stronger family (for example Neon) for hard parts or after a failed repair |
| Independent tests and checks, diagnosis that needs an isolated sandbox, review that runs checks | Codex CLI when supported and enabled | Use the eligible Sol model at `high` by default. Use `xhigh` or the eligible Astra model for hard diagnosis. |
| Independent review of a CLI worker's change | Codex first when supported, enabled and eligible for the task. It runs available checks in a read-only sandbox. | Use a different executor or model family from the author and preserve reviewer independence |
| No CLI worker suitable or available | Native subagent | Tier from the platform config |
| L0 edits and explanations | Leader | - |

Model names are examples. Select from the current catalog each turn.

**Review fallback.** When Codex CLI is unavailable or unsuitable, review an Agy-authored change in this order.

1. A fresh Agy turn, with no resumed conversation, using a different eligible family from the author's, for example Hydrogen after a Neon author. On Agy the review role has file tools only, so the reviewer reports the checks to run and the Leader or a sandboxed worker runs them.
2. A native subagent from a different model family.
3. If neither is available, the Leader can review directly and disclose the missing independence where the workflow permits self-review. Keep required independent reviews on HOLD, including the two-reviewer minimum for each Spec or Plan, FULL_TEAM gates and L3 Gate 2.

A fresh turn of the author's same executor and family never qualifies as independent review. An Agy reviewer can also serve as a second reviewer alongside Codex when two independent reviewers are required, for example for a Spec or Plan. Check observed worker identity and model evidence when assigning independent review to Dot. A new Dot item alone supplies no independence or approval evidence.

## Model policy

[`worker-model-policy.json`](worker-model-policy.json) limits Agy and Codex CLI to allowed vendors and families and to the newest version within each family. Families have separate release cadences and pricing tiers. Agy uses Gemini. Codex CLI uses the newest Sol (economical, the default) or the newest Astra (premium, for hard work). Choose by difficulty. If a provider has no eligible model, follow the executor priorities for another eligible worker.

`inspect` marks each model with `eligible` and, when not eligible, `ineligible_reason` (`VENDOR_NOT_ALLOWED`, `OLDER_VERSION`, `FAMILY_NOT_ALLOWED` or `UNRECOGNIZED_MODEL`). `run` refuses an ineligible model with `MODEL_NOT_ELIGIBLE` before launching anything.

Dot uses the chat's saved model and effort for fresh batches. The [Dot worker picker](control-policy.md#dot-worker-picker) uses the current Codex App Server catalog. Dot's internal tools determine whether they can launch a worker with that pair. Follow-ups use the original run's settings.

## Activate in the Leader chat

1. Open the project in Codex or Claude Code with Coding Team installed. Use the prerequisites for [Agy](#agy-worker), [Codex CLI](#codex-cli-worker) or [Dot](#dot-worker).
2. Send `/coding-team agy on`, `/coding-team codex on` on Claude Code or `/coding-team dot on` on Codex. `/coding-team all on` enables all workers supported by the current Leader in one operation. When Dot is enabled, the Leader posts the numbered choices before opening the [worker picker](control-policy.md#dot-worker-picker). Each setting defaults to OFF for the actual chat and canonical worktree.
3. Send the provider's `off` command or `/coding-team all off` to stop new starts. Existing turns can finish and be acknowledged. Use `/coding-team status` to inspect the settings and `/coding-team help` to list controls.

The Leader runs the installed `command` entry for these controls using the current runtime chat identity. Only a direct user request authorizes an opt-in change.

## Workspace scope and parallel work

The managed routes use a shared lease under `~/.coding-team` for each canonical workspace across Leader apps and chats. A run holds the lease through verification and acknowledgment, subject to the [Dot lease deadline](#dot-reservation-expiry). Before any handoff, check `/coding-team status` and verify the workspace is free. Keep the Leader and native agents from writing to a reserved workspace. Use separate authorized worktrees for simultaneous managed turns. Ensure their files and shared resources permit parallel work. Preserve unrelated edits in the current workspace and choose a separate worktree or defer the run if the worker's baseline cannot cover them safely.

One Dot batch uses one worktree lease and may include independently scoped items with non-overlapping write ownership. Items can share read scope. Separate dependent items and any read and write scopes that conflict. The Dot room also has its own reservation within the current profile, even when another worktree is free. Coordinate other profiles and manual Dot room activity separately. Before transferring a reservation, follow the recovery guidance for [Agy and Codex CLI](#acknowledge-and-continue) or [Dot](#dot-reservation-expiry).

## Agy and Codex CLI turns

### Select and dispatch

Use the installed `coding_team.py` with the workspace selected as the tool's working directory. The examples use `python` as shorthand for the interpreter needed by your installation. Use `--platform codex` for a Codex Leader and `--platform claude-code` for a Claude Code Leader.

1. Select the role and scope, then apply the [executor priorities](#executor-priorities). Follow the [workspace and parallel work guidance](#workspace-scope-and-parallel-work). The runner checks the provider opt-in and reserves the worktree at launch. Record the workspace status at handoff because the CLI baseline covers assigned paths.
2. Use `python <skill-dir>/scripts/coding_team.py external inspect <provider> --platform <leader>`. `<provider>` is `agy` or `codex`; `<leader>` is `codex` or `claude-code`. Choose an eligible model ID from the returned catalog using the work's difficulty, the available quota groups and the user's preferences. Make a fresh selection each turn. The runtime refuses an ID that disappeared or has exhausted known quota. An unknown quota leaves availability unverified. If usable models are unavailable, check the workspace before transferring the assignment to a native agent.
3. Use `python <skill-dir>/scripts/coding_team.py external run <provider> --platform <leader>` with one UTF-8 JSON object on standard input. Use a unique `run_id` for each turn and preserve the `work_item_id` for related turns. Pass the original user requirements and exact artifact or baseline in the assignment when asking for review. The runner checks the model and quota again, then returns one JSON result. Every run result that passes preflight includes `quota` (`{"remaining_fraction": <preflight value or null>, "quota_group": <id or null>}`), plus `quota_warning: true` when `remaining_fraction` is a number below `0.1`. If an Agy or Codex turn finishes as `ERROR` with `CLI_FAILED`, the runner re-inspects the catalog once (best effort) and upgrades `reason` to `MODEL_QUOTA_EXHAUSTED` with quota `detail` when the selected model now has `remaining_fraction` `0` (preserving `requires_ack` and all other result fields).

```json
{
  "run_id": "config-review-1",
  "work_item_id": "config-review",
  "variant": "ct-reviewer",
  "model": "<id returned by inspect>",
  "prompt": "Review config.json against the authorized requirements and report file evidence.",
  "read_paths": ["config.json"],
  "write_paths": [],
  "timeout_seconds": 120
}
```

For Codex, `"network": true` (writer turns only) allows package installs for that turn. Add `"effort"` with one of the model's listed `efforts` (for example `"high"`; new Codex levels such as `"persistent"` are accepted when the catalog lists them); Agy encodes effort in the model ID and refuses `effort`. `timeout_seconds` defaults to `600` (max `3600`). A CLI worker turn's deadline is its own `timeout_seconds`, chosen by difficulty, not `review_deadline_seconds`.

Give writing roles explicit relative file paths. For `ct-test-engineer`, provide `test_paths` covering the assigned writes. `check_outputs` is only for writer roles (within `write_paths` for `ct-developer`, or `test_paths` for `ct-test-engineer`); review roles report verification results in their response. Treat runtime results as worker evidence. Check scope, actual changes and tests before accepting the work. Report the effective model only when it is observed from the runtime. Keep a captured result with your normal planning record when you need it across context changes.

Claude Code's own shell permissions apply to the Leader's CLI calls. Run `external run` in the background when `timeout_seconds` approaches or exceeds the shell tool's foreground limit. The default 600-second worker deadline can outlast a shell command capped at 10 minutes. Read the single JSON result when the command finishes. If the shell or runner stops first, recover with the original `run_id` as described below.

Worker turns never wait for a person: Codex runs with approvals off, and agy runs in print mode where a confirmation is refused. A refused or failed agy tool call is counted in `tool_issues` (`denied`, `failed`) instead of failing the turn.

Tool output inside worker events is truncated to 4096 characters per string before capture (command strings are kept whole). After compaction, stdout is capped at 16 MiB; stderr keeps only its last 256 KiB and never fails a turn. An oversized turn runs to completion instead of being killed mid-turn and is reported as `OUTPUT_LIMIT` (requires ack).

### Agy worker

The official `agy` CLI must be installed and authenticated on the same machine. Turns launch in the selected workspace. [Antigravity headless mode](https://antigravity.google/docs/cli/headless/)

Agy turns use file tools (writers run with `--mode accept-edits`) and agy's own search tool. Writer roles with a shell (`ct-developer`, `ct-test-engineer`) also run terminal commands with the user's full rights (user decision, 2026-12-03): agy's `--sandbox` does not stop a command from writing outside the workspace (verified on agy 1.5.21), so for these roles every scope limit is ADVISORY and a prompt injection in project content could act with the user's rights. Review roles keep the terminal denied, `ct-reviewer-verify` included, so independent reviews stay read-only; run verify reviews on Codex. Agy implementers run their own tests and report the exact commands and outputs; the Leader still verifies the result.

### Codex CLI worker

Claude Code can use an authenticated official Codex CLI or a complete Windows Codex app bundle. [Codex non-interactive mode](https://developers.openai.com/codex/noninteractive)

Codex turns run `codex exec --json` inside the Codex sandbox. The user's `config.toml` is not loaded (`--ignore-user-config`), so its sandbox mode, MCP servers and plugins never reach a worker; sign-in still comes from `CODEX_HOME`, and only its `[windows] sandbox` mode (`elevated` or `unelevated`, default `unelevated`) is copied; any other value or an unreadable config stops the turn with `SANDBOX_UNVERIFIED`. Roles without writes run `read-only` (write scope ENFORCED by the sandbox); writers run `workspace-write`; writes outside the workspace and `TEMP` are blocked (verified on Codex 0.171), while any workspace file is writable (write scope ADVISORY). A Codex read-only review cannot run test suites that write temporary files (the sandbox blocks them); give independent test runs to `ct-test-engineer` on Codex (`workspace-write`) instead. Network is off unless the Leader adds `"network": true` to a writer turn that must install packages: the sandbox does not stop reads of credential files, so network plus reads could send them out. Grant it only for that step. Approvals and web search are off, and multi-agent, apps, hooks, memories, plugins, image generation, browser and computer use are disabled. Codex reads files and runs tests and checks through its sandboxed shell, so roles without a terminal capability still get a shell that cannot write or reach the network.

Codex 0.171 still offers `collaboration.spawn_agent` with every switch off. Any collaboration call, or a command that starts another agent or AI CLI, ends the turn as `NESTED_EXECUTION`; a command that touches a credential store (`.ssh`, `.aws`, `auth.json`, `.credentials.json`, `.git-credentials`, `.netrc`, gcloud) ends it as `PROTECTED_READ`. Encoded PowerShell is refused the same way. Both checks read the event stream after the fact. A `NESTED_EXECUTION` turn still returns its final answer flagged `response_untrusted: true` (as Agy does), but a turn that touched a credential store returns no answer, since it may echo the secret; a pattern check can be bypassed, so no-delegation and credential protection are ADVISORY for Codex. Real enforcement needs a separate OS user or a Codex read-deny setting. Global `AGENTS.md` instructions and installed skills still apply, so a worker may follow them (for example by running an indexing tool) and touch files outside its assignment; check the actual workspace changes before acknowledging. The Codex CLI does not report the model it actually used, so the effective model stays unverified, and it reports no quota. The runner uses a real `codex` executable on `PATH`, else the newest complete Codex app bundle under `%LOCALAPPDATA%\OpenAI\Codex\bin`. The job holds ownership until the actor checks the actual file changes and the runner confirms process quiescence.

### Acknowledge and continue

When the result requires acknowledgment, verify that the whole CLI process tree has stopped and compare the workspace against the baseline. Use `python <skill-dir>/scripts/coding_team.py external ack <provider> --platform <leader>` with JSON input such as `{"run_id":"config-review-1","evidence":"Runtime confirmed the process tree stopped. Observed no staged, unstaged or untracked changes against the baseline."}`. Use evidence from your actual verification. The same runtime chat, provider and workspace must own the turn. In case of uncertainty, preserve the held ownership and work on unaffected scopes.

If the runner stops before returning a result, use the original run ID and compare the workspace against the baseline before acknowledging it. The runtime independently checks whether the recorded Windows job has stopped, and treats a run held by a crashed runner as stopped and acknowledgeable after a reboot or after the originating Windows session logs off. A recovered turn without a result has no conversation ID available for continuation.

For a correction, send a new `run_id` and add `"resume_run_id": "<previous acknowledged run ID>"` to the next `run` request. Keep the same workspace, work item and `variant`. The adapter uses the conversation ID recorded for that turn.

For a prelaunch failure such as an unavailable CLI or exhausted quota, choose another eligible model or use a native subagent after confirming the workspace is free. `/coding-team status` reports counts for this chat as `external_workers.<provider>.active_runs`. `workspace_busy` covers held turns in the same canonical workspace across chats and Leader profiles using the shared lease registry. Treat `WORKSPACE_BUSY`, an unknown outcome or unavailable state as a hold until you can verify and reconcile the affected scope.

## Dot worker

Use Dot from an opted-in Windows Codex Leader chat with the selected Git workspace as the command's working directory. Dot's signed-in account needs access to its personal Dot room and the connected computer. Coding Team uses the official Codex CLI's `/dot` interface with automated terminal input. It requires no browser, `cli2api`, or manual terminal interaction.

### Inspect and dispatch

Run the inspection entry point with ordinary Python. It checks whether the official executable can be discovered without launching it. The automatic search uses the Codex app's bundled executable under `%LOCALAPPDATA%\OpenAI\Codex`. For a trusted official installation at a different path, set `CODING_TEAM_DOT_CODEX_EXE` to its absolute executable path. Keep a custom `CODEX_HOME` at an absolute path outside the assigned workspace. Discovery reports the executable and leaves account, room, computer permissions and model entitlements unverified. Check the selected pair and readiness in `/coding-team status` before dispatching a fresh batch. An enabled chat with no saved pair, including a chat activated before this feature, needs `/coding-team dot select agent` before starting a fresh batch. The run and reconcile commands use `uv` to load the actual script dependencies.

```powershell
python -B '<skill-dir>/scripts/coding_team.py' external inspect dot --platform codex
uv run --script '<skill-dir>/scripts/coding_team.py' external run dot --platform codex
```

Supply one UTF-8 JSON object on standard input to `run`. Use a unique `run_id` for the batch and a unique `item_id` for each of one to six independent items. The run ID becomes the batch ID sent to Dot. Each item names a role variant and describes its objective and acceptance criteria in `prompt`. Ask workers to follow relevant callers, contracts, tests, and local guidance within the declared read scope in the canonical Git workspace. Request file and line references, the checks actually run and their outcomes, and any missing input or capability that blocks the work. Keep the final output concise enough for the terminal to show the complete response.

All paths are relative to the canonical repository. The required `read_paths` key lists exact files and may be empty. Use optional `read_roots` to add existing directories for read-only discovery. Set `read_roots` to `["."]` to authorize discovery across the entire tracked repository. Discovery adds only regular files in the Git index and skips indexed symlinks and submodules. A missing tracked file or a linked ancestor of a selected regular file blocks the snapshot. Include a needed ignored or untracked file by its exact path in `read_paths`. Dot read scope has no file count limit. The controller records working-tree hashes at reservation and checks discovery and the baseline again before sending. Dot receives the root declarations and explicit paths, then discovers relevant files in those roots. The transport still limits the inline batch JSON to 8 KiB. This read scope is ADVISORY. Declare exact files in `write_paths` and, where applicable, `test_paths` for a test engineer's assigned writes or `check_outputs` for approved outputs from a verification role.

```json
{
  "run_id": "config-work-1",
  "items": [
    {
      "item_id": "config-review",
      "variant": "ct-reviewer",
      "prompt": "Compare the defaults in config.json with the contract in docs/config. Cite file and line references for any mismatch, or say which defaults agree.",
      "read_paths": ["config.json"],
      "read_roots": ["docs/config"],
      "write_paths": []
    },
    {
      "item_id": "normalize-units",
      "variant": "ct-developer",
      "prompt": "Update src/units.py so normalize_units returns the original value for a blank unit. Leave edits unstaged and report the changes.",
      "read_paths": ["src/units.py"],
      "write_paths": ["src/units.py"]
    }
  ],
  "timeout_seconds": 180
}
```

To audit the entire repository, give each independent worker a separate question and the full tracked read scope. For example, a batch can review architectural boundaries and test coverage independently.

```json
{
  "run_id": "repo-audit-1",
  "items": [
    {
      "item_id": "architecture",
      "variant": "ct-architect",
      "prompt": "Audit cross-module boundaries and caller contracts. Cite concrete defects with file and line references.",
      "read_paths": [],
      "read_roots": ["."],
      "write_paths": []
    },
    {
      "item_id": "test-coverage",
      "variant": "ct-reviewer",
      "prompt": "Audit tests against implementation contracts. Report missing regression cases and file and line evidence.",
      "read_paths": [],
      "read_roots": ["."],
      "write_paths": []
    }
  ]
}
```

Give each file one writer and dispatch dependent work separately. Items can share read scope. An item's write or output path conflicts with another item's read root even when the path does not exist yet. With a full-repository reader, any other item's assigned write or output conflicts. That reader's own explicitly assigned writes remain subject to its role's exact path limits. Leave Git changes unstaged before dispatch. Assign fresh writing runs in a Git workspace with no pre-existing tracked or untracked edits. If the Codex CLI asks whether it can trust the workspace, the run stops before submitting to Dot. The file allowlists and role instructions are ADVISORY for Dot's connected-computer tools. The [Dot room and worktree reservations](#dot-reservation-expiry) start before dispatch.

For a fresh run without `resume_run_id`, Coding Team saves the selected model and effort with the run and inserts that pair into the [Dot prompt](dot-batch-prompt.md). The prompt instructs Dot to coordinate only and pass the pair as tool arguments when launching a fresh internal worker for each item. If Dot cannot launch a worker with that pair, report the launch failure and keep the saved setting. The user can choose a different pair with `/coding-team dot select agent`. Workers neither delegate nor post to the room. Dot starts workers in parallel when slots are available and queues other items for later waves. A later wave follows the same result rules. Dot retries a launch rejected for lack of slots only after the tool confirms that it did not start. If the tool may have accepted a launch, Dot tracks the existing attempt.

### Verify, reconcile and acknowledge

Dot sends exactly one final message. It starts with the matching `BEGIN_<request_id>` marker and ends with the matching `END_<request_id>` marker on its own line. The JSON envelope between the markers returns one result or error per item in input order, except for a whole-batch error. `room_observation` describes the visible terminal evidence. An item with status `ok` can contain a worker's report that missing context blocked the assignment. Check the actual work and findings before accepting any item.

The full per-file fingerprint is retained in local state and the returned JSON baseline. For a large repository audit, capture the CLI JSON to a local file and inspect the result status, item results, and file counts without placing the entire fingerprint inventory in the Leader's chat context.

Every item includes `task_name` and `sub_agent`, which may be `null`. `task_name` is the exact nonblank name from the matched dispatch receipt. `sub_agent` records `model`, `reasoning_effort`, and `source`. Source `dot_report` represents both effective values reported by Dot's internal tool for the matched run. When either is unavailable, source `dot_dispatch_request` represents the pair actually submitted in the accepted launch. The effective settings remain unverified in that case. `execution_evidence` summarizes the task names Dot reported. The terminal has no independent trace that establishes worker identity or effective model settings. This metadata supplies no approval for a gate.

If delivery or completion is uncertain, reconcile the original run through a read-only lookup of its existing response. Supply the original `run_id`, `items`, and `resume_run_id` when present in a UTF-8 JSON object on standard input. The normalized declaration must match the original digest. Reconciliation uses the read scope and model settings frozen at reservation and performs no new discovery. Previously submitted runs without a saved pair retain the original `gpt-6.2-sol` / `ultra` settings for reconciliation and eligible follow-ups. You may set `timeout_seconds` for the lookup. Reconciliation still works when Dot is OFF and sends no new batch.

```powershell
uv run --script '<skill-dir>/scripts/coding_team.py' external reconcile dot --platform codex
```

Acknowledge only after a terminal batch with no `task_state_unknown` items. Compare the actual Git status and diff against the recorded baseline, verify that every changed file is in the assigned scope, and perform the necessary tests or checks. Review generated artifacts separately if they are inside existing ignored directories. Supply the original `run_id` and your observed verification `evidence` in a UTF-8 JSON object on standard input. Acknowledgment returns a workspace fingerprint. Read-only reconciliation can check the original run while its lease is live.

```powershell
python -B '<skill-dir>/scripts/coding_team.py' external ack dot --platform codex
```

```json
{
  "run_id": "config-work-1",
  "evidence": "Compared the workspace to the recorded baseline. Only src/units.py changed, the diff matches the assignment, and the unit tests passed."
}
```

### Dot reservation expiry

Each new Dot batch holds the profile's Dot room and the shared worktree for at most 1,200 seconds (20 minutes) from reservation. Acknowledgment, a known failure before sending, or a [user-confirmed handoff](control-policy.md#dot-worker-picker) after a terminal response releases them sooner. Dot's `timeout_seconds` defaults to 1,200 and can shorten the transport wait. Use a shorter wait, such as 1,100 seconds, to leave time to reconcile the same request if the transport stops first. A later lookup, another chat, or signing out and back in uses the same lease deadline. Reservations created under the previous ten-minute limit keep their original deadline. Undated Dot records from earlier versions keep their history and no longer reserve resources.

At expiry another chat can request Dot through normal admission, including when the original runner has exited. The local lease can expire while a remote worker is still running or writing. Dot's own room readiness and the fresh-run worktree checks still apply. A final response received too late cannot reopen the expired run or its lease. A confirmed result recorded in time can still be acknowledged after expiry if its old registry entry has not been displaced and the workspace checks pass. Once a later admission has displaced the entry, start a new batch with the verified context.

### Follow-up

To ask an existing worker for a correction, use `external run dot` with a new unique `run_id` and top-level `resume_run_id` identifying the acknowledged previous batch. Select one or more independent items from that batch. Keep the same `item_id`, role variant, and exact `read_paths`, `read_roots`, `write_paths`, `test_paths`, and `check_outputs` declarations for each selected item. The new `prompt` describes the correction or clarification. It may use the context retained by the original internal worker.

```json
{
  "run_id": "config-work-2",
  "resume_run_id": "config-work-1",
  "items": [
    {
      "item_id": "normalize-units",
      "variant": "ct-developer",
      "prompt": "Adjust the previous change to handle whitespace-only units too. Report the updated behavior and the checks you performed.",
      "read_paths": ["src/units.py"],
      "write_paths": ["src/units.py"]
    }
  ]
}
```

The controller automatically selects a separate English follow-up prompt and inserts the original run's model and effort even if the current chat selection has changed. Dot uses `collaboration.followup_task` with each stored exact `task_name`, giving the original worker access to the context it retains. The worker reports any necessary earlier detail that is no longer available so the Leader can provide it explicitly. Dot must report unavailable or uncertain continuation as an error and must not create a replacement worker. Prompt and receipt metadata remain advisory evidence of worker identity.

Continue the chain with the same Dot account and room that launched the original worker. A different account has its own workers. If you switch accounts, start a fresh run there.

The controller checks the acknowledged parent snapshot against the current Git-visible status and file hashes, along with the declared scope. Previously acknowledged unstaged changes can remain in the workspace for the correction, so staging or committing them is unnecessary. A changed snapshot or scope is rejected. Each submitted continuation consumes its predecessor item. Use the new acknowledged run as the next predecessor. A definite pre-submit failure allows a new run ID with the same predecessor. Disjoint items from an earlier batch remain eligible while that batch's acknowledged snapshot is still current. Correct several independent items together if their writes will change the shared snapshot. Unselected sibling files remain protected in a continued chain. Runs from before follow-up support without saved worker identities, and reported task names associated with different initial batches in the same profile, cannot be resumed. Coding Team retains technical metadata in its local state, with no stored worker prompts or results.

Verify and acknowledge each follow-up as a separate run with its own lease. Waiting between acknowledged rounds does not expire their identity or snapshots. If delivery is uncertain while the lease is live, reconcile that run with its original input, including `resume_run_id`. An expired submitted continuation still consumes its predecessor items. Continue with a fresh batch that includes the available context if there is no verified successor to resume.
## Error details

Error results may carry a non-sensitive `detail` object (no file contents, env values, prompts, command text or credentials):

- `PROTECTED_READ`: `{"rule": "credential_path" | "encoded_powershell" | "base64_decode"}`
- `NESTED_EXECUTION`: `{"rule": "collab_tool" | "worker_command"}`
- `WORKSPACE_BUSY`: `{"holders": [...]}` with `{"source": "this_store", "provider", "run_id", "state", "same_chat"}` for own-store runs or `{"source": "other_store", "platform", "run_id"}` for registry leases. An unreadable peer store adds `"state": "UNVERIFIABLE"`. The result may include a hint to reconcile an uncertain Dot run or to verify the workspace and acknowledge a same-chat run. A different chat's Leader owns its acknowledgment.
- `DOT_ROOM_BUSY`: the current room holder's run ID, worktree, state and remaining lease. Activation and agent selection report this conflict before changing settings when another chat is the holder.
- `DOT_LEASE_EXPIRED`: the old local reservation ended. Preserve the run's last recorded outcome and use another run ID for fresh work.
- `DOT_ACK_LEASE_SUPERSEDED`: the original registry entry is unavailable for a late acknowledgment. Another admission may have taken over the worktree.
- `INVALID_ASSIGNMENT`: `{"field", "paths", "problem"}` where `problem` is one of `missing`, `not_file`, `link`, `git_dir`, `outside_workspace`, `invalid_path`, `duplicate` or `scope`
- `INVALID_PAYLOAD`: `{"field", "constraint"}`, `{"field": [<names>], "constraint": "unknown field"}`, `{"missing": [...]}`, `{"required": ["run_id", "evidence"]}` (on `ack` shape errors), or `{"constraint": "one UTF-8 JSON object up to 256 KiB on stdin"}`
- `MODEL_QUOTA_EXHAUSTED`: `{"quota_group", "reset_time"}` when provided by the catalog (earliest `reset_time` among that group's buckets with `remaining_fraction` `0`, else earliest overall)
