# Mem Instructions for Cline

Use Mem through MCP when available.

Policy modes are optional: `off` disables hook activity, `advisory` relies on
instructions only, `assist` auto-injects/records through hooks when available,
and `enforce` fails missing hook lifecycle checkpoints.

Before non-trivial work, call `mem_prepare` for the current goal and repo scope.
Record failed commands, test results, decisions, rejected approaches, user
corrections, and file-specific lessons with `mem_record`.

Use `mem_observe` or `mem_record` with kind `note` for uncertain assistant
inferences; review inbox items before trusting them.

Before finalizing, call `mem_finish` with success/failure, tests run, and
remaining risk. Use Mem for engineering memory, not source-code indexing.

Use Lesson Cards and structured Error Book output before retrying a failure, and
inspect/audit any memory that appears stale. Review Memory Inbox before trusting
weak inferred memories.

For automatic context injection, adapt
`docs/integrations/cline-hooks.mem.example.json` to your Cline hook settings.
