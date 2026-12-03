# External CLI workers

The supported pairs on Windows are **Codex Leader → Antigravity CLI (`agy`)** and **Claude Code Leader → Antigravity CLI (`agy`)**. Coding Team runs the installed official executable using its current sign-in and permissions. Each turn launches from the workspace selected by the Leader and exits when the turn ends. The Leader owns the assignment, integration and verification. See [Antigravity headless mode](https://antigravity.google/docs/cli/headless/).

## Activate in the Leader chat

1. Open the project in Codex or Claude Code with Coding Team installed. The official `agy` CLI needs to be available and authenticated on the same machine.
2. Send `/coding-team agy on` to give the Leader the option to use Agy. The preference defaults to OFF for each chat and worktree.
3. Send `/coding-team agy off` to stop new starts for that chat and worktree. Existing turns can finish and be acknowledged. Use `/coding-team status` to inspect the setting and `/coding-team help` to list controls.

The Leader runs the installed `command` entry for these controls using the current runtime chat identity. Only a direct user request authorizes an opt-in change. Turning a provider on gives the Leader a choice of executor for future assignments.

## Select and dispatch

Use the installed `coding_team.py` with the workspace selected as the tool's working directory. The examples use `python` as shorthand for the interpreter needed by your installation and `--platform codex`; a Claude Code Leader passes `--platform claude-code` to `inspect`, `run` and `ack`.

1. Select the role and scope, then apply the [executor priorities](../SKILL.md#roles-and-delegation). Check the workspace before delegating. Keep a single writer for a workspace occupied by a CLI turn, including work by the Leader and native agents. Use independent authorized worktrees for simultaneous CLI turns. The runner checks Agy opt-in again at launch and reserves the workspace through acknowledgment.
2. Use `python <skill-dir>/scripts/coding_team.py external inspect agy --platform <leader>`. Choose a model ID from the returned catalog using the work's difficulty, the available quota groups and the user's preferences. `<leader>` is `codex` or `claude-code`. Make a fresh selection each turn. The runtime refuses an ID that disappeared or has exhausted known quota. An unknown quota leaves availability unverified. If usable models are unavailable, check the workspace before transferring the assignment to a native agent.
3. Use `python <skill-dir>/scripts/coding_team.py external run agy --platform <leader>` with one UTF-8 JSON object on standard input. Use a unique `run_id` for each turn and preserve the `work_item_id` for related turns. Pass the original user requirements and exact artifact or baseline in the assignment when asking for review. The runner checks the model and quota again, then returns one JSON result.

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

On Claude Code the shell tool stops a foreground command after at most 10 minutes. Run `external run` as a background command when the turn may take longer, and read the single JSON result when it finishes. If the shell or runner stops first, recover with the original `run_id` as described below.

Agy turns use file tools for reading and editing. Give the worker the relevant files, documentation or excerpts, and any captured output it needs to reason from. The Leader or a native worker runs required terminal and browser checks. The job holds ownership until the actor checks the actual file changes and the runner confirms process quiescence.

## Acknowledge and continue

When the result requires acknowledgment, verify that the whole CLI process tree has stopped and compare the workspace against the baseline. Use `python <skill-dir>/scripts/coding_team.py external ack agy --platform <leader>` with JSON input such as `{"run_id":"config-review-1","evidence":"Runtime confirmed the process tree stopped. Observed no staged, unstaged or untracked changes against the baseline."}`. Use evidence from your actual verification. The same runtime chat, provider and workspace must own the turn. In case of uncertainty, preserve the held ownership and work on unaffected scopes.

If the runner stops before returning a result, use the original run ID and compare the workspace against the baseline before acknowledging it. The runtime independently checks whether the recorded Windows job has stopped. A recovered turn without a result has no conversation ID available for continuation.

For a correction, send a new `run_id` and add `"resume_run_id": "<previous acknowledged run ID>"` to the next `run` request. Keep the same workspace, work item and role. The adapter uses the conversation ID recorded for that turn.

For a prelaunch failure such as an unavailable CLI or exhausted quota, choose another eligible model or use a native subagent after confirming the workspace is free. In `/coding-team status`, `external_workers.agy.active_runs` counts this chat's turns and `workspace_busy` covers held turns in the same scope across chats. Treat `WORKSPACE_BUSY`, an unknown outcome or unavailable state as a hold until you can verify and reconcile the affected scope.
