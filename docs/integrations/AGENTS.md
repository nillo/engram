# Engram Instructions for Codex

For non-trivial coding tasks, call `engram_prepare` before planning or editing.
Use MCP tools when available; use the CLI fallback only when MCP is unavailable.

Policy modes are optional: `off` disables hook activity, `advisory` relies on
instructions only, `assist` auto-injects/records through hooks when available,
and `enforce` fails missing hook lifecycle checkpoints.

If you wire `engram-hook` into Codex lifecycle hooks, injection is speak-once:
one slim packet at session start, silence afterwards unless new high-signal
memory appears, plus a compact anti-repeat card when a tool failure matches a
known Lesson Card. With hooks active, skip the manual `engram_prepare` /
`engram_finish` lifecycle and only record what hooks cannot see.

Record durable engineering events with `engram_record`: decisions, rejected
approaches, failed commands, test results, user corrections, file references,
and remaining open loops.

Use `engram_observe` or `engram_record` with kind `note` for uncertain assistant
inferences; review inbox items before trusting them.

Before final response, commit the outcome with `engram_finish`.

For known failure loops, inspect `engram_lessons` and `engram_error_book` in
structured mode. If a memory looks stale, inspect it with `engram memory <id>` or
`engram_inspect`, check `engram audit --memory-id <id>`, and review `engram inbox`.

Use Engram for engineering experience. Do not treat it as a codebase index.
