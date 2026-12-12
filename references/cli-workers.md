# External CLI workers

The supported pairs on Windows are **Codex Leader → Antigravity CLI (`agy`)**, **Claude Code Leader → Antigravity CLI (`agy`)** and **Claude Code Leader → Codex CLI (`codex`)**. Coding Team runs the installed official executable using its current sign-in and permissions. Each turn launches from the workspace selected by the Leader and exits when the turn ends. The Leader owns the assignment, integration and verification. See [Antigravity headless mode](https://antigravity.google/docs/cli/headless/) and [Codex non-interactive mode](https://developers.openai.com/codex/noninteractive).

## Executor priorities

The Leader usually runs a premium model. Spend it on coordination, Specs, Plans and acceptance, and send token-heavy work to opted-in CLI workers.

| Work | Executor | Model guidance (choose from `inspect`) |
| --- | --- | --- |
| Implementation with its own test runs, default from L1 up | Agy | An economical eligible family (for example Gemini Hydrogen) at high or xhigh; a stronger family (for example Neon) for hard parts or after a failed repair |
| Independent tests and checks, diagnosis that needs an isolated sandbox, review that runs checks | Codex | The eligible Sol model, effort `high`; `xhigh`, or the eligible Astra model, for hard diagnosis |
| Independent review of a CLI worker's change | Codex first when enabled and it has quota: it runs checks in a read-only sandbox and finds more defects | Never the author's executor and model |
| No CLI worker suitable or available | Native subagent | Tier from the platform config |
| L0 edits and explanations | Leader | - |

Model names are examples; models change, so select from the current catalog each turn.

**Review fallback.** When Codex is not enabled, not supported by this Leader, or out of quota, review an Agy-authored change in this order:
1. A fresh Agy turn, with no resumed conversation, using a different eligible family from the author's, for example Hydrogen after a Neon author. On Agy the review role has file tools only, so the reviewer reports the checks to run and the Leader or a sandboxed worker runs them.
2. A native subagent from a different model family.
3. If neither is available, the Leader's own review, disclosed as not independent—only when no rule requires independent review. Required reviews (the two-reviewer minimum for each Spec/Plan, FULL_TEAM gates, and L3 Gate 2) HOLD instead.

A fresh turn of the author's same executor and family is never independent review. An Agy reviewer can also serve as a second reviewer next to Codex when two independent reviewers are required, for example for a Spec or Plan.

## Model policy

[`worker-model-policy.json`](worker-model-policy.json) limits each provider to allowed vendors and families, and to the newest version within each family. Families are parallel price tiers with their own release cadence, so a newer premium release does not retire the current economical model; an older version of the same family is never eligible. Today this means Agy uses only Gemini models (not the Claude models it also offers) and Codex uses the newest Sol (economical, the default) or the newest Astra (premium, for hard work); the Leader chooses by difficulty. If no allowed family has a model, no model is eligible and the Leader uses a native subagent.

`inspect` marks each model with `eligible` and, when not eligible, `ineligible_reason` (`VENDOR_NOT_ALLOWED`, `OLDER_VERSION`, `FAMILY_NOT_ALLOWED` or `UNRECOGNIZED_MODEL`). `run` refuses an ineligible model with `MODEL_NOT_ELIGIBLE` before launching anything.

## Activate in the Leader chat

1. Open the project in Codex or Claude Code with Coding Team installed. The official `agy` CLI, and for Codex workers the Codex app or CLI, needs to be available and authenticated on the same machine.
2. Send `/coding-team agy on` (or, on Claude Code, `/coding-team codex on`) to give the Leader the option to use that worker. `/coding-team all on` enables every worker the current Leader supports in one step. The preference defaults to OFF for each chat, worktree and provider.
3. Send `/coding-team agy off` or `/coding-team codex off` to stop new starts for that chat and worktree. Existing turns can finish and be acknowledged. Use `/coding-team status` to inspect the setting and `/coding-team help` to list controls.

The Leader runs the installed `command` entry for these controls using the current runtime chat identity. Only a direct user request authorizes an opt-in change. Turning a provider on gives the Leader a choice of executor for future assignments.

## Select and dispatch

Use the installed `coding_team.py` with the workspace selected as the tool's working directory. The examples use `python` as shorthand for the interpreter needed by your installation and `--platform codex`; a Claude Code Leader passes `--platform claude-code` to `inspect`, `run` and `ack`.

1. Select the role and scope, then apply the [executor priorities](../SKILL.md#roles-and-delegation). Check the workspace before delegating. Before a writer turn, commit or stash unrelated edits, because the baseline covers only assigned paths. Keep a single writer for a workspace occupied by a CLI turn, including work by the Leader and native agents. Use independent authorized worktrees for simultaneous CLI turns. The runner checks the provider opt-in again at launch and reserves the workspace exclusively through acknowledgment via a shared lease registry under `~/.coding-team`, independent of app profiles.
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

On Claude Code, allow the Leader's own CLI calls so it never stops for a permission prompt, for example in `~/.claude/settings.json`: `"permissions": {"allow": ["Bash(python <skill-dir>/scripts/coding_team.py *)", "PowerShell(python <skill-dir>/scripts/coding_team.py *)"]}` with the skill directory written as `C:/...`. Run `external run` in the background unless `timeout_seconds` is well under the shell tool's foreground limit (for example, Claude Code's shell tool stops a foreground command after at most 10 minutes, so even the default 600s turn can be cut off in the foreground), and read the single JSON result when it finishes. If the shell or runner stops first, recover with the original `run_id` as described below.

Worker turns never wait for a person: Codex runs with approvals off, and agy runs in print mode where a confirmation is refused. A refused or failed agy tool call is counted in `tool_issues` (`denied`, `failed`) instead of failing the turn.

Tool output inside worker events is truncated to 4096 characters per string before capture (command strings are kept whole). After compaction, stdout is capped at 16 MiB; stderr keeps only its last 256 KiB and never fails a turn. An oversized turn runs to completion instead of being killed mid-turn and is reported as `OUTPUT_LIMIT` (requires ack).

Agy turns use file tools (writers run with `--mode accept-edits`) and agy's own search tool. Writer roles with a shell (`ct-developer`, `ct-test-engineer`) also run terminal commands with the user's full rights (user decision, 2026-12-03): agy's `--sandbox` does not stop a command from writing outside the workspace (verified on agy 1.5.21), so for these roles every scope limit is ADVISORY and a prompt injection in project content could act with the user's rights. Review roles keep the terminal denied, `ct-reviewer-verify` included, so independent reviews stay read-only; run verify reviews on Codex. Agy implementers run their own tests and report the exact commands and outputs; the Leader still verifies the result.

Codex turns run `codex exec --json` inside the Codex sandbox. The user's `config.toml` is not loaded (`--ignore-user-config`), so its sandbox mode, MCP servers and plugins never reach a worker; sign-in still comes from `CODEX_HOME`, and only its `[windows] sandbox` mode (`elevated` or `unelevated`, default `unelevated`) is copied; any other value or an unreadable config stops the turn with `SANDBOX_UNVERIFIED`. Roles without writes run `read-only` (write scope ENFORCED by the sandbox); writers run `workspace-write`; writes outside the workspace and `TEMP` are blocked (verified on Codex 0.171), while any workspace file is writable (write scope ADVISORY). A Codex read-only review cannot run test suites that write temporary files (the sandbox blocks them); give independent test runs to `ct-test-engineer` on Codex (`workspace-write`) instead. Network is off unless the Leader adds `"network": true` to a writer turn that must install packages: the sandbox does not stop reads of credential files, so network plus reads could send them out. Grant it only for that step. Approvals and web search are off, and multi-agent, apps, hooks, memories, plugins, image generation, browser and computer use are disabled. Codex reads files and runs tests and checks through its sandboxed shell, so roles without a terminal capability still get a shell that cannot write or reach the network.

Codex 0.171 still offers `collaboration.spawn_agent` with every switch off. Any collaboration call, or a command that starts another agent or AI CLI, ends the turn as `NESTED_EXECUTION`; a command that touches a credential store (`.ssh`, `.aws`, `auth.json`, `.credentials.json`, `.git-credentials`, `.netrc`, gcloud) ends it as `PROTECTED_READ`. Encoded PowerShell is refused the same way. Both checks read the event stream after the fact. A `NESTED_EXECUTION` turn still returns its final answer flagged `response_untrusted: true` (as Agy does), but a turn that touched a credential store returns no answer, since it may echo the secret; a pattern check can be bypassed, so no-delegation and credential protection are ADVISORY for Codex. Real enforcement needs a separate OS user or a Codex read-deny setting. Global `AGENTS.md` instructions and installed skills still apply, so a worker may follow them (for example by running an indexing tool) and touch files outside its assignment; check the actual workspace changes before acknowledging. The Codex CLI does not report the model it actually used, so the effective model stays unverified, and it reports no quota. The runner uses a real `codex` executable on `PATH`, else the newest complete Codex app bundle under `%LOCALAPPDATA%\OpenAI\Codex\bin`. The job holds ownership until the actor checks the actual file changes and the runner confirms process quiescence.

## Acknowledge and continue

When the result requires acknowledgment, verify that the whole CLI process tree has stopped and compare the workspace against the baseline. Use `python <skill-dir>/scripts/coding_team.py external ack <provider> --platform <leader>` with JSON input such as `{"run_id":"config-review-1","evidence":"Runtime confirmed the process tree stopped. Observed no staged, unstaged or untracked changes against the baseline."}`. Use evidence from your actual verification. The same runtime chat, provider and workspace must own the turn. In case of uncertainty, preserve the held ownership and work on unaffected scopes.

If the runner stops before returning a result, use the original run ID and compare the workspace against the baseline before acknowledging it. The runtime independently checks whether the recorded Windows job has stopped, and treats a run held by a crashed runner as stopped and acknowledgeable after a reboot or after the originating Windows session logs off. A recovered turn without a result has no conversation ID available for continuation.

For a correction, send a new `run_id` and add `"resume_run_id": "<previous acknowledged run ID>"` to the next `run` request. Keep the same workspace, work item and `variant`. The adapter uses the conversation ID recorded for that turn.

For a prelaunch failure such as an unavailable CLI or exhausted quota, choose another eligible model or use a native subagent after confirming the workspace is free. In `/coding-team status`, `external_workers.<provider>.active_runs` counts this chat's turns and `workspace_busy` covers held turns in the same scope across chats and Leader profiles via the shared lease registry under `~/.coding-team`. Treat `WORKSPACE_BUSY`, an unknown outcome or unavailable state as a hold until you can verify and reconcile the affected scope.

Error results may carry a non-sensitive `detail` object (no file contents, env values, prompts, command text or credentials):

- `PROTECTED_READ`: `{"rule": "credential_path" | "encoded_powershell" | "base64_decode"}`
- `NESTED_EXECUTION`: `{"rule": "collab_tool" | "worker_command"}`
- `WORKSPACE_BUSY`: `{"holders": [...]}` with `{"source": "this_store", "provider", "run_id", "state", "same_chat"}` for own-store runs or `{"source": "other_store", "platform", "run_id"}` (plus `"state": "UNVERIFIABLE"` when the peer store cannot be read) for registry leases, along with `hint`: `Verify the workspace, then run: external ack <provider> with {"run_id": "<id>", "evidence": "..."}` for a same-chat holder, otherwise `Another chat or app owns this workspace; its Leader must acknowledge the run.`
- `INVALID_ASSIGNMENT`: `{"field", "paths", "problem"}` where `problem` is one of `missing`, `not_file`, `link`, `git_dir`, `outside_workspace`, `invalid_path`, `duplicate` or `scope`
- `INVALID_PAYLOAD`: `{"field", "constraint"}`, `{"field": [<names>], "constraint": "unknown field"}`, `{"missing": [...]}`, `{"required": ["run_id", "evidence"]}` (on `ack` shape errors), or `{"constraint": "one UTF-8 JSON object up to 256 KiB on stdin"}`
- `MODEL_QUOTA_EXHAUSTED`: `{"quota_group", "reset_time"}` when provided by the catalog (earliest `reset_time` among that group's buckets with `remaining_fraction` `0`, else earliest overall)
