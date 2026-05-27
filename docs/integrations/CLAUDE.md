# Mem Instructions for Claude Code

Before non-trivial engineering work, call `mem_start` and `mem_prepare`.

Policy modes are optional: `off` disables hook activity, `advisory` relies on
instructions only, `assist` auto-injects/records through hooks when available,
and `enforce` fails missing hook lifecycle checkpoints.

During work, call `mem_record` for decisions, rejected approaches, failed
commands, test results, user corrections, and file-specific lessons.

Use `mem_observe` or `mem_record` with kind `note` for uncertain assistant
inferences; review inbox items before trusting them.

Before finalizing, call `mem_finish` with the outcome, tests run, and remaining
risk. Periodically call `mem_sleep` to consolidate raw episodes into the Error
Book and living engineering wiki.

Use `mem_lessons` and `mem_error_book` with `mode: "structured"` before retrying
known failures. Use `mem_inspect`, `mem_audit`, and `mem_inbox` when a recalled
memory looks stale or surprising.

Use Mem for engineering memory, not source-code indexing.

For automatic context injection, configure Claude Code hooks with
`docs/integrations/claude-settings.mem.example.json`. The `UserPromptSubmit`
hook injects `mem_prepare` output before Claude reasons about the prompt.
