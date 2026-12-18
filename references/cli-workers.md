# External CLI workers

On Windows, a Codex Leader can use two managed worker routes, Antigravity CLI (`agy`) and Dot (`dot`). Coding Team runs the installed official CLI using its current sign-in and permissions. The Leader owns the assignment, integration and verification.

## Executor priorities

Choose the role and scope before choosing a worker. When the Leader is the Codex desktop app on Windows and Dot is ON for the current chat and workspace, use [Dot](#dot-worker) first for each eligible delegated assignment. This includes investigation, implementation, review, repair and terminal, browser or desktop UI checks when the internal worker has the required tools and authorization. Keep user-selected modes, exact model pins, role boundaries, independent reviews and gates in force.

For an eligible Codex Leader, check `/coding-team status` to confirm Dot is ON before [inspecting Dot](#inspect-and-dispatch). Inspection confirms executable discovery. Account, room and tool access can still block the run. A definite inability to start or perform the assignment allows fallback once the workspace is free. If delivery or completion is uncertain, keep the reservation and reconcile the original run. Verify and acknowledge any terminal result that requires acknowledgment before reassigning affected work. Independent work can continue on an authorized free scope.

Apply the following guidance when Dot is off, unsupported, unavailable or ineligible. Prefer an opted-in [Agy worker](#agy-worker) for visual UI design and implementation or bounded routine file work when its tools, model, quota and workspace fit. For demanding architecture, diagnosis, implementation or review, compare Agy and native workers by the assignment's quality and tool needs. Use a native worker when an external worker is unavailable or unsuitable and the workspace is free. Report the concrete reason for falling back from enabled Dot. These priorities are ADVISORY.

## Activate in the Leader chat

1. Open the project in Codex with Coding Team installed. Use the prerequisites for [Agy](#agy-worker) or [Dot](#dot-worker).
2. Send `/coding-team agy on` or `/coding-team dot on` to enable the provider according to the [executor priorities](#executor-priorities). When Dot is enabled, the Leader posts the numbered choices in chat before opening its [worker picker](control-policy.md#dot-worker-picker). Each setting defaults to OFF for the actual Codex chat and canonical workspace. Use `/coding-team all on` to opt into both in one operation and open the picker when Dot is enabled.
3. Send `/coding-team agy off` or `/coding-team dot off` to stop new starts for that provider, or `/coding-team all off` to stop both in one operation. Existing turns can finish and be acknowledged. Use `/coding-team status` to inspect settings and `/coding-team help` to list controls.

The Leader runs the installed `command` entry for these controls using the current runtime chat identity. Only a direct user request authorizes an opt-in change.

## Agy worker

The official `agy` CLI must be available and authenticated on the same machine. Its turns launch in the workspace selected by the Leader and the CLI exits when the turn ends. [Antigravity headless mode](https://antigravity.google/docs/cli/headless/)

### Select and dispatch

Use the installed `coding_team.py` with the workspace selected as the tool's working directory. The examples use `python` as shorthand for the interpreter needed by your installation.

1. Select the role and scope, then apply the [executor priorities](#executor-priorities). Check the workspace before delegating. Keep a single writer for a workspace occupied by a CLI turn, including work by the Leader and native agents. Use independent authorized worktrees for simultaneous CLI turns. The runner checks Agy opt-in again at launch and reserves the workspace through acknowledgment.
2. Use `python <skill-dir>/scripts/coding_team.py external inspect agy --platform codex`. Choose a model ID from the returned catalog using the work's difficulty, the available quota groups and the user's preferences. Favor an economical model that meets the quality needs of routine work. Make a fresh selection each turn. The runtime refuses an ID that disappeared or has exhausted known quota. An unknown quota leaves availability unverified. If usable models are unavailable, check the workspace before transferring the assignment to a native agent.
3. Use `python <skill-dir>/scripts/coding_team.py external run agy --platform codex` with one UTF-8 JSON object on standard input. Use a unique `run_id` for each turn and preserve the `work_item_id` for related turns. Pass the original user requirements and exact artifact or baseline in the assignment when asking for review. The runner checks the model and quota again, then returns one JSON result.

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

Give writing roles explicit relative file paths. For `ct-test-engineer`, provide `test_paths` covering the assigned writes. Use `check_outputs` for any approved output of a verification role. Treat runtime results as worker evidence. Check scope, actual changes and tests before accepting the work. Report the effective model only when it is observed from the runtime. Keep a captured result with your normal planning record when you need it across context changes.

Agy turns use file tools for reading and editing. Give the worker the relevant files, documentation or excerpts, and any captured output it needs to reason from. Assign substantial checks that require tools Agy lacks through the [executor priorities](#executor-priorities). The Leader can run quick confirmation checks. The job holds ownership until the actor checks the actual file changes and the runner confirms process quiescence.

### Acknowledge and continue

When the result requires acknowledgment, verify that the whole CLI process tree has stopped and compare the workspace against the baseline. Use `python <skill-dir>/scripts/coding_team.py external ack agy --platform codex` with JSON input such as `{"run_id":"config-review-1","evidence":"Runtime confirmed the process tree stopped. Observed no staged, unstaged or untracked changes against the baseline."}`. Use evidence from your actual verification. The same runtime chat, provider and workspace must own the turn. In case of uncertainty, preserve the held ownership and work on unaffected scopes.

If the runner stops before returning a result, use the original run ID and compare the workspace against the baseline before acknowledging it. The runtime independently checks whether the recorded Windows job has stopped. A recovered turn without a result has no conversation ID available for continuation.

For a correction, send a new `run_id` and add `"resume_run_id": "<previous acknowledged run ID>"` to the next `run` request. Keep the same workspace, work item and role. The adapter uses the conversation ID recorded for that turn.

For a prelaunch failure such as an unavailable CLI or exhausted quota, choose another eligible model or use a native subagent after confirming the workspace is free. In `/coding-team status`, `external_workers.agy.active_runs` counts this chat's turns and `workspace_busy` covers held turns in the same scope across chats. Treat `WORKSPACE_BUSY`, an unknown outcome or unavailable state as a hold until you can verify and reconcile the affected scope.

## Dot worker

Use Dot from an opted-in Windows Codex Leader chat with the selected Git workspace as the command's working directory. Dot's signed-in account needs access to its personal Dot room and the connected computer. Coding Team uses the official Codex CLI's `/dot` interface with automated terminal input. It requires no browser, `cli2api`, or manual terminal interaction.

### Inspect and dispatch

Run the inspection entry point with ordinary Python. It checks whether the official executable can be discovered without launching it. The automatic search uses the Codex app's bundled executable under `%LOCALAPPDATA%\OpenAI\Codex`. For a trusted official installation at a different path, set `CODING_TEAM_DOT_CODEX_EXE` to its absolute executable path. Keep a custom `CODEX_HOME` at an absolute path outside the assigned workspace. Discovery reports the executable and leaves account, room, computer permissions and model entitlements unverified. Check the selected pair and readiness in `/coding-team status` before dispatching a fresh batch. An enabled chat with no saved pair, including a chat activated before this feature, needs `/coding-team dot agent` before starting a fresh batch. The run and reconcile commands use `uv` to load the actual script dependencies.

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

Give each file one writer and dispatch dependent work separately. Items can share read scope. An item's write or output path conflicts with another item's read root even when the path does not exist yet. With a full-repository reader, any other item's assigned write or output conflicts. That reader's own explicitly assigned writes remain subject to its role's exact path limits. Leave Git changes unstaged before dispatch. Assign fresh writing runs in a Git workspace with no pre-existing tracked or untracked edits. If the Codex CLI asks whether it can trust the workspace, the run stops before submitting to Dot. The file allowlists and role instructions are ADVISORY for Dot's connected-computer tools. While the batch holds the workspace, keep the Leader and other workers from writing to it. Coding Team reserves the workspace and serializes Dot batches in the current Codex profile until acknowledgment. Coordinate other Codex profiles or manual use of the same Dot room separately.

For a fresh run without `resume_run_id`, Coding Team saves the selected model and effort with the run and inserts that pair into the [Dot prompt](dot-batch-prompt.md). The prompt instructs Dot to coordinate only and pass the pair as tool arguments when launching a fresh internal worker for each item. If Dot cannot launch a worker with that pair, report the launch failure and keep the saved setting. The user can choose a different pair with `/coding-team dot agent`. Workers neither delegate nor post to the room. Dot starts workers in parallel when slots are available and queues other items for later waves. A later wave follows the same result rules. Dot retries a launch rejected for lack of slots only after the tool confirms that it did not start. If the tool may have accepted a launch, Dot tracks the existing attempt.

### Verify, reconcile and acknowledge

Dot sends exactly one final message. It starts with the matching `BEGIN_<request_id>` marker and ends with the matching `END_<request_id>` marker on its own line. The JSON envelope between the markers returns one result or error per item in input order, except for a whole-batch error. `room_observation` describes the visible terminal evidence. An item with status `ok` can contain a worker's report that missing context blocked the assignment. Check the actual work and findings before accepting any item.

The full per-file fingerprint is retained in local state and the returned JSON baseline. For a large repository audit, capture the CLI JSON to a local file and inspect the result status, item results, and file counts without placing the entire fingerprint inventory in the Leader's chat context.

Every item includes `task_name` and `sub_agent`, which may be `null`. `task_name` is the exact nonblank name from the matched dispatch receipt. `sub_agent` records `model`, `reasoning_effort`, and `source`. Source `dot_report` represents both effective values reported by Dot's internal tool for the matched run. When either is unavailable, source `dot_dispatch_request` represents the pair actually submitted in the accepted launch. The effective settings remain unverified in that case. `execution_evidence` summarizes the task names Dot reported. The terminal has no independent trace that establishes worker identity or effective model settings. This metadata supplies no approval for a gate.

If delivery or completion is uncertain, reconcile the original run through a read-only lookup of its existing response. Supply the original `run_id`, `items`, and `resume_run_id` when present in a UTF-8 JSON object on standard input. The normalized declaration must match the original digest. Reconciliation uses the read scope and model settings frozen at reservation and performs no new discovery. Previously submitted runs without a saved pair retain the original `gpt-6.2-sol` / `ultra` settings for reconciliation and eligible follow-ups. You may set `timeout_seconds` for the lookup. Reconciliation still works when Dot is OFF and sends no new batch.

```powershell
uv run --script '<skill-dir>/scripts/coding_team.py' external reconcile dot --platform codex
```

Acknowledge only after a terminal batch with no `task_state_unknown` items. Compare the actual Git status and diff against the recorded baseline, verify that every changed file is in the assigned scope, and perform the necessary tests or checks. Review generated artifacts separately if they are inside existing ignored directories. Supply the original `run_id` and your observed verification `evidence` in a UTF-8 JSON object on standard input. Acknowledgment returns a workspace fingerprint. Keep the reservation while the outcome is uncertain and use read-only reconciliation to check the original run.

```powershell
python -B '<skill-dir>/scripts/coding_team.py' external ack dot --platform codex
```

```json
{
  "run_id": "config-work-1",
  "evidence": "Compared the workspace to the recorded baseline. Only src/units.py changed, the diff matches the assignment, and the unit tests passed."
}
```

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

Verify and acknowledge the follow-up as a separate run. If delivery is uncertain, reconcile that run with its original input, including `resume_run_id`. Preserve the workspace reservation while its outcome is unknown.
