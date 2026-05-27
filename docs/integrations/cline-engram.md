# Engram Instructions for Cline

Use Engram through MCP when available.

Policy modes are optional: `off` disables hook activity, `advisory` relies on
instructions only, `assist` auto-injects/records through hooks when available,
and `enforce` fails missing hook lifecycle checkpoints.

Before non-trivial work, call `engram_prepare` for the current goal and repo scope.
Record failed commands, test results, decisions, rejected approaches, user
corrections, and file-specific lessons with `engram_record`.

Use `engram_observe` or `engram_record` with kind `note` for uncertain assistant
inferences; review inbox items before trusting them.

Before finalizing, call `engram_finish` with success/failure, tests run, and
remaining risk. Use Engram for engineering memory, not source-code indexing.

Use Lesson Cards and structured Error Book output before retrying a failure, and
inspect/audit any memory that appears stale. Review Memory Inbox before trusting
weak inferred memories.

For automatic context injection, adapt
`docs/integrations/cline-hooks.engram.example.json` to your Cline hook settings.
