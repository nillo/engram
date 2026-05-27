# Engram Instructions for OpenCode

Use Engram through MCP when available. If MCP is not configured, use the `engram` CLI.

Policy modes are optional: `off` disables hook activity, `advisory` relies on
instructions only, `assist` auto-injects/records through hooks when available,
and `enforce` fails missing hook lifecycle checkpoints.

Flow:

```text
before work  -> engram_prepare(goal, scope)
during work  -> engram_record(decisions, failures, tests, files, corrections)
after work   -> engram_finish(outcome, success, risk)
periodically -> engram_sleep(scope)
```

Use `engram_observe` or `engram_record` with kind `note` for uncertain assistant
inferences; review inbox items before trusting them.

Use `engram_lessons`, `engram_inbox`, `engram_inspect`, `engram_audit`, and structured
`engram_error_book` when debugging stale memory or repeated failures.

Engram should store engineering lessons and warnings, not source-code contents.
