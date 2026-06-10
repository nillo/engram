# Engram Instructions for Claude Code

Engram runs hook-first. With the hooks from
`docs/integrations/claude-settings.engram.example.json` installed in assist
mode, the lifecycle is automatic and deliberately quiet:

- **One packet per session.** `SessionStart` (and the first `UserPromptSubmit`)
  injects a slim context packet — lessons, prior failures, warnings — sized
  under Claude Code's 10k-char hook output cap. Later prompts inject nothing
  unless genuinely new high-signal memory appears (`--reinject delta`, the
  default; use `off` for strict start-only or `full` for legacy per-prompt
  injection, also settable via `ENGRAM_HOOK_REINJECT`).
- **Reactive anti-repeat cards.** When a `PostToolUse` / `PostToolUseFailure`
  failure matches a Lesson Card from an earlier session, Engram emits one
  compact card ("known failure / avoid X / fix Y / proof Z") via
  `hookSpecificOutput.additionalContext`. Each lesson speaks at most once per
  session, capped at five cards.
- **Silent capture.** Failed commands, test results, and outcomes are recorded
  without printing anything. `Stop` derives success from test evidence
  (fail→pass = success, no signal = no reinforcement) and `PreCompact` runs
  consolidation.

What the agent should still do through MCP:

- `engram_record` for what hooks cannot see: decisions, rejected approaches,
  user corrections, open loops.
- `engram_lessons` / `engram_error_book` (`mode: "structured"`) before retrying
  a known-fragile area; `engram_think` on a mid-session pivot.
- `engram_inspect`, `engram_audit`, `engram_inbox` when recall looks stale or
  surprising.

Policy modes: `off` (no hook activity), `advisory` (one reminder per session),
`assist` (default, behavior above), `enforce` (tool/stop checkpoints fail
without a prepared session).

Use Engram for engineering memory, not source-code indexing.
