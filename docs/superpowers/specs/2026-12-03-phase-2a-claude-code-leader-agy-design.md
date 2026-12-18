# Phase 2A: Claude Code Leader → Agy CLI workers (short design)

Approved by the user in chat on 2026-12-03.

## Intent

Phase 1 lets a Codex Leader run headless Antigravity CLI (`agy`) turns as workers. Phase 2A gives the same capability to a Claude Code Leader. Phase 2B (later) adds Codex CLI as a worker for the Claude Code Leader.

## Goals / non-goals

- Goal: `/coding-team agy on|off`, `status`, `external inspect|run|ack agy --platform claude-code` work from a Claude Code chat, with the same safety (opt-in per chat and workspace, single writer, Windows job quiescence, ack) as phase 1.
- Non-goal: a Codex CLI adapter (2B), Claude CLI as a worker, non-Windows support.
- Anti-goal: a second runtime or Claude-specific fork of the worker controller.

## Approaches

| Approach | Trade-off | Decision |
| --- | --- | --- |
| Extend the existing pair check to a table of supported Leader → provider pairs | Smallest change; reuses the tested controller, store and agy adapter | Chosen |
| Separate controller for Claude Code | Duplicates safety-critical code | Rejected |
| Claude Code native subagents wrapping agy | Adds an extra model hop and loses ack/ownership checks | Rejected |

## Design

- `scripts/ct_cli_workers.py`: `SUPPORTED_PAIRS = {('codex','agy'), ('claude-code','agy')}`. Self-pair check normalizes `claude-code` → `claude`. `status()` reports every provider supported for the Leader. Help text lists pairs per Leader.
- `scripts/ct_platform.py`: `EXTERNAL_WORKER_LEADERS = ('codex', 'claude-code')`, used by `coding_team.py` (status gate) and `ct_install.py` (hold the worker state lock during install/recover so scripts are not replaced under a running controller).
- Chat identity on Claude Code: `CLAUDE_CODE_SESSION_ID` (already in `platforms/claude-code.json`).
- Docs: `references/cli-workers.md`, `references/control-policy.md`, README describe both Leaders. Claude Code's shell tool stops a foreground command after at most 10 minutes, so the Leader runs `external run` in the background (or keeps `timeout_seconds` well below the limit) and reads the single JSON result when it finishes; an interrupted runner is recovered with the original `run_id` as in phase 1.
- Codex-only installer ABI binding (`_native_binding`) stays Codex-only.

## Left to the builder

Exact help wording; test layout.
