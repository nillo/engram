# Engram Instructions for OpenCode

Use Engram through MCP when available. If MCP is not configured, use the `engram` CLI.

Policy modes are optional: `off` disables hook activity, `advisory` relies on
instructions only, `assist` auto-injects/records through hooks when available,
and `enforce` fails missing hook lifecycle checkpoints.

Flow (manual, when no hooks are wired):

```text
before work  -> engram_prepare(goal, scope)
during work  -> engram_record(decisions, failures, tests, files, corrections)
after work   -> engram_finish(outcome, success, risk)
periodically -> engram_sleep(scope)
```

If `engram-hook` is wired into OpenCode lifecycle events instead, injection is
speak-once (one slim packet at session start, then silence unless new
high-signal memory appears, plus a reactive anti-repeat card on known-failure
matches) and the prepare/finish steps above happen automatically — only
`engram_record` for decisions, rejected approaches, and corrections remains the
agent's job.

Use `engram_observe` or `engram_record` with kind `note` for uncertain assistant
inferences; review inbox items before trusting them.

Use `engram_lessons`, `engram_inbox`, `engram_inspect`, `engram_audit`, and structured
`engram_error_book` when debugging stale memory or repeated failures.

Engram should store engineering lessons and warnings, not source-code contents.
