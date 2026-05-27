# Mem Instructions for Codex

For non-trivial coding tasks, call `mem_prepare` before planning or editing.
Use MCP tools when available; use the CLI fallback only when MCP is unavailable.

Policy modes are optional: `off` disables hook activity, `advisory` relies on
instructions only, `assist` auto-injects/records through hooks when available,
and `enforce` fails missing hook lifecycle checkpoints.

Record durable engineering events with `mem_record`: decisions, rejected
approaches, failed commands, test results, user corrections, file references,
and remaining open loops.

Use `mem_observe` or `mem_record` with kind `note` for uncertain assistant
inferences; review inbox items before trusting them.

Before final response, commit the outcome with `mem_finish`.

For known failure loops, inspect `mem_lessons` and `mem_error_book` in
structured mode. If a memory looks stale, inspect it with `mem memory <id>` or
`mem_inspect`, check `mem audit --memory-id <id>`, and review `mem inbox`.

Use Mem for engineering experience. Do not treat it as a codebase index.
