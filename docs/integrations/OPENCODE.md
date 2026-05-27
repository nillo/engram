# Mem Instructions for OpenCode

Use Mem through MCP when available. If MCP is not configured, use the `mem` CLI.

Policy modes are optional: `off` disables hook activity, `advisory` relies on
instructions only, `assist` auto-injects/records through hooks when available,
and `enforce` fails missing hook lifecycle checkpoints.

Flow:

```text
before work  -> mem_prepare(goal, scope)
during work  -> mem_record(decisions, failures, tests, files, corrections)
after work   -> mem_finish(outcome, success, risk)
periodically -> mem_sleep(scope)
```

Use `mem_observe` or `mem_record` with kind `note` for uncertain assistant
inferences; review inbox items before trusting them.

Use `mem_lessons`, `mem_inbox`, `mem_inspect`, `mem_audit`, and structured
`mem_error_book` when debugging stale memory or repeated failures.

Mem should store engineering lessons and warnings, not source-code contents.
