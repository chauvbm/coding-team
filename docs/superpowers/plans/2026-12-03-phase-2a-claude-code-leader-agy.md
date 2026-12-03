# Phase 2A: Claude Code Leader → Agy CLI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a Claude Code Leader run Agy CLI workers through the existing external-worker runtime.

**Architecture:** Replace the hard-coded `('codex','agy')` pair with a table of supported pairs, gate status/installer locking on a shared list of Leader platforms, and document the Claude Code specifics.

**Tech Stack:** Python 3.11+ standard library, `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-03-phase-2a-claude-code-leader-agy-design.md`

## Global Constraints

- Windows only for CLI workers, as in phase 1.
- Chat identity on Claude Code comes from `CLAUDE_CODE_SESSION_ID`.
- `SKILL.md` stays platform-neutral (`tests/test_skill_docs.py::test_skill_is_platform_neutral`).
- Codex installer ABI binding (`_native_binding`) stays Codex-only.

## Review Focus

- Claude Code Leader asking for `codex` or `claude` provider → `PAIR_UNSUPPORTED` / `SELF_PAIR_UNSUPPORTED`, never a launch.
- Antigravity Leader → `status` shows no external workers; `agy on` fails with `PAIR_UNSUPPORTED`.
- Claude Code chat without `CLAUDE_CODE_SESSION_ID` → `TRUSTED_CHAT_REQUIRED`.
- Opt-in is scoped per Leader platform: `agy on` in a Codex chat does not enable a Claude Code chat with the same id.
- Install/recover on claude-code holds the worker state lock like Codex.

---

### Task 1: Pair table, status and installer lock

**Files:**
- Modify: `scripts/ct_platform.py` (add `EXTERNAL_WORKER_LEADERS`)
- Modify: `scripts/ct_cli_workers.py` (`SUPPORTED_PAIRS`, `adapter_for`, `providers_for`, `status`, `help_lines`)
- Modify: `scripts/coding_team.py` (`_external_status`, help)
- Modify: `scripts/ct_install.py` (`_component_lock`, `_infra_paths`)
- Test: `tests/test_cli_workers.py`, `tests/test_cli.py`

**Interfaces:**
- Produces: `ct_platform.EXTERNAL_WORKER_LEADERS = ('codex', 'claude-code')`; `ct_cli_workers.SUPPORTED_PAIRS = frozenset({('codex','agy'), ('claude-code','agy')})`; `ct_cli_workers.providers_for(leader: str) -> tuple[str, ...]`; `ct_cli_workers.help_lines(leader: str | None = None) -> list[str]`.

- [ ] Write failing tests: `adapter_for('claude-code','agy')` returns `ct_agy_cli`; `adapter_for('claude-code','claude')` → `SELF_PAIR_UNSUPPORTED`; `adapter_for('claude-code','codex')` and `adapter_for('antigravity','agy')` → `PAIR_UNSUPPORTED`; CLI test: install claude-code, `/coding-team agy on` with `CLAUDE_CODE_SESSION_ID`, `status` shows `external_workers.agy.enabled == True`, and the same chat id under `--platform codex` stays disabled; antigravity status `external_workers == {}`.
- [ ] Run `python -m unittest tests.test_cli_workers tests.test_cli` → new tests FAIL.
- [ ] Implement.
- [ ] Run full suite → PASS.

### Task 2: Documentation

**Files:** `references/cli-workers.md`, `references/control-policy.md`, `README.md`, `docs/smoke/platform-smoke.md` if it names the pair.

- [ ] Describe both supported pairs, `--platform claude-code`, and background execution for turns that may exceed the Claude Code shell limit.
- [ ] Run `python -m unittest tests.test_skill_docs` → PASS.

### Task 3: Release

- [ ] Commit, push `main`.
- [ ] `install --dry-run` then `install` for `claude-code`, `codex`, `antigravity`; `doctor` each.
- [ ] From this Claude Code chat: `/coding-team agy on`, `external inspect agy`, one read-only `ct-reviewer` run, `ack`.
