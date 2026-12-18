# Phase 2B: Claude Code Leader → Codex CLI and Agy CLI workers (design)

Approved by the user in chat on 2026-12-03, including the executor priorities and the model rule below.

## Intent

The Leader runs a premium model and should spend it on coordination, Specs, Plans and acceptance. Token-heavy work (implementation, tests, debugging, review) goes to cheaper external CLI workers. Phase 2A added Agy for a Claude Code Leader; 2B adds Codex CLI, and fixes how the Leader picks executors and models.

## Goals / non-goals / anti-goals

- Goal: `claude-code → codex` pair with `/coding-team codex on|off`, `external inspect|run|ack codex`, same ownership, quiescence and ack rules as Agy.
- Goal: a runtime-enforced model rule so workers never use an older model version or a premium family.
- Goal: executor priorities that keep implementation away from the Leader.
- Non-goal: Codex Leader → Codex, Claude CLI as a worker, non-Windows.
- Anti-goal: running Codex with the user's `danger-full-access` sandbox, or letting a worker start nested agents.

## Approaches

| Approach | Trade-off | Decision |
| --- | --- | --- |
| New `ct_codex_cli.py` adapter behind the existing controller (find/inspect/prepare/decode) | Reuses tested ownership, job and ack code; one new module | Chosen |
| Codex `app-server` protocol | Richer metadata, but experimental and long-lived | Rejected |
| Model rule as guidance only | Leader can still drift to an old cheap-looking model | Rejected; enforced in `inspect`/`run` |

## Codex adapter (verified against codex-cli 0.171.0-alpha.13.2)

- Executable: a real `codex.exe` on `PATH` first; else the newest `%LOCALAPPDATA%\OpenAI\Codex\bin\<hash>\codex.exe` that has `codex-code-mode-host.exe` beside it. Never a binary inside the workspace, never `~/.codex/.sandbox-bin` (it lacks the helper and cannot read files).
- Catalog: `codex debug models` (JSON). Hidden models are dropped. Quota is `UNKNOWN`; effective model is not reported by the CLI, so it stays `null` (`unverified`).
- Invocation: `exec --json` (new) or `exec resume <thread_id>` (follow-up), prompt on stdin, with `-c sandbox_mode="read-only"` for roles without writes and `"workspace-write"` otherwise, `-c approval_policy="never"`, `--skip-git-repo-check`, `-m <model>`, optional `-c model_reasoning_effort="<effort>"`, and `--disable multi_agent --disable multi_agent_v2 --disable apps --disable hooks --disable memories`. Do not pass `--ignore-user-config` (removes the Windows sandbox setup) or `--ignore-rules` (with the disables, the shell tool disappears; reproduced twice).
- Output: JSONL `thread.started` (thread id = conversation id) … `turn.completed`. Success needs exactly one terminal `turn.completed`, a final `agent_message`, matching thread id on resume, exit 0. `turn.failed`/`error` → `CLI_FAILED`. A command that runs `coding_team.py … external`, `agy`, `codex exec` or `claude -p` → `NESTED_EXECUTION`. Config warnings (`item.type == "error"`) are ignored.
- Guarantees: read-only roles report `write_scope: ENFORCED` (Codex sandbox); writing roles `ADVISORY` (whole workspace is writable).
- Codex can run commands inside its sandbox, so test and verify roles can run checks themselves.

## Model rule (all providers, runtime-enforced)

Policy file `references/worker-model-policy.json`:

```json
{"schema_version": 1, "providers": {
  "agy": {"vendors": ["gemini"], "families": null},
  "codex": {"vendors": ["gpt"], "families": ["sol"]}}}
```

`families: null` allows every parsed family of an allowed vendor. Agy is Gemini-only (user decision 2026-12-03): Claude models offered through Agy are never used.

- Model ids are parsed into vendor, version and family: `gemini-4-neon-high` → (gemini, 4, neon); `gpt-6.2-sol` → (gpt, 6.2, sol); `claude-opus-5-5-low` → (claude, 5.5, opus). Unparsed ids (orchestrators, `codex-auto-review`) are ineligible.
- The latest version is computed per vendor over every listed model, any family. A model is eligible only if its vendor is allowed, its version equals that latest version and its family is allowed. So today Codex workers get only `gpt-6.2-sol` (6.2 is latest; `astra` is premium; `luna`/`terra` have no 6.2), and Agy workers get Gemini 4 Hydrogen, Neon and Carbon.
- `inspect` annotates each model with `eligible` and `ineligible_reason` (`VENDOR_NOT_ALLOWED`, `OLDER_VERSION`, `FAMILY_NOT_ALLOWED`, `UNRECOGNIZED_MODEL`); `run` refuses an ineligible model with `MODEL_NOT_ELIGIBLE`. If nothing is eligible the Leader falls back to a native subagent.
- `run` accepts optional `effort`; it must be one of the model's listed efforts (Codex). Agy encodes effort in the model id and rejects `effort`.

## Executor priorities (Leader)

| Work | Executor | Model guidance |
| --- | --- | --- |
| Implementation (default for L1+ when a CLI worker is enabled) | Agy | Hydrogen high/xhigh; Neon high/xhigh for hard parts or after a failed repair |
| Writing and running tests, debugging that needs reproduction, review that runs checks | Codex | latest eligible Sol, effort high; xhigh for hard diagnosis |
| Independent review of Agy's code | Codex, or Agy with a different family | never the same executor and model as the author |
| Both CLIs unavailable or unsuitable | native subagent | tier from platform config |
| Leader itself | only L0 (one-line edits, explanations) | — |

Model ids in docs are examples; the Leader chooses from `inspect` each turn.

## Left to the builder

Exact error strings beyond the reasons above; test layout; doc wording.
