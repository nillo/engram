# CLAUDE Instructions

<!-- engram:start -->
## Engram Memory Instructions for Claude Code

Use Engram as the engineering memory layer for this repository.

- Policy modes are optional: `off` disables hook activity, `advisory` relies on instructions only, `assist` auto-injects/records through hooks when available, and `enforce` makes hook checkpoints fail if required memory state is missing.
- Before non-trivial coding work, call `engram_prepare` with the current goal, repo scope, and known files/symbols.
- Start durable work with `engram_start` when the task spans meaningful implementation or debugging.
- During work, call `engram_record` for decisions, rejected approaches, failed commands, test results, user corrections, file references, and remaining open loops.
- Use `engram_observe` or `engram_record` with kind `note` for uncertain assistant inferences; those memories require inbox review before they are trusted.
- Before retrying known failure areas, inspect `engram_lessons` and `engram_error_book` with `mode: "structured"`.
- Before final response, call `engram_finish` with the outcome, tests run, files touched, and remaining risk.
- Use `engram_inbox`, `engram_inspect`, and `engram_audit` when recalled memory looks stale, weak, or surprising.
- Use Engram for engineering experience only. Do not treat it as a source-code index or a replacement for tests.

If MCP tools are unavailable, use the CLI fallback: `uv run engram ...`.
<!-- engram:end -->
