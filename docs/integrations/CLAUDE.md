# Engram Instructions for Claude Code

Before non-trivial engineering work, call `engram_start` and `engram_prepare`.

Policy modes are optional: `off` disables hook activity, `advisory` relies on
instructions only, `assist` auto-injects/records through hooks when available,
and `enforce` fails missing hook lifecycle checkpoints.

During work, call `engram_record` for decisions, rejected approaches, failed
commands, test results, user corrections, and file-specific lessons.

Use `engram_observe` or `engram_record` with kind `note` for uncertain assistant
inferences; review inbox items before trusting them.

Before finalizing, call `engram_finish` with the outcome, tests run, and remaining
risk. Periodically call `engram_sleep` to consolidate raw episodes into the Error
Book and living engineering wiki.

Use `engram_lessons` and `engram_error_book` with `mode: "structured"` before retrying
known failures. Use `engram_inspect`, `engram_audit`, and `engram_inbox` when a recalled
memory looks stale or surprising.

Use Engram for engineering memory, not source-code indexing.

For automatic context injection, configure Claude Code hooks with
`docs/integrations/claude-settings.engram.example.json`. The `UserPromptSubmit`
hook injects `engram_prepare` output before Claude reasons about the prompt.
