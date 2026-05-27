# AGENTS Instructions

<!-- engram:start -->
## Engram Memory Instructions for Codex

Use Engram as the engineering memory layer for this repository.

- Policy modes are optional: `off` disables hook activity, `advisory` relies on instructions only, `assist` auto-injects/records through hooks when available, and `enforce` fails missing hook lifecycle checkpoints.
- Before non-trivial coding work, call `mem_prepare` with the current goal, repo scope, and known files/symbols.
- Start durable work with `mem_start` when the task spans meaningful implementation or debugging.
- During work, call `mem_record` for decisions, rejected approaches, failed commands, test results, user corrections, file references, and remaining open loops.
- Use `mem_observe` or `mem_record` with kind `note` for uncertain assistant inferences; those memories require inbox review before they are trusted.
- Before retrying known failure areas, inspect `mem_lessons` and `mem_error_book` with `mode: "structured"`.
- Before final response, call `mem_finish` with the outcome, tests run, files touched, and remaining risk.
- Use `mem_inbox`, `mem_inspect`, and `mem_audit` when recalled memory looks stale, weak, or surprising.
- Use Engram for engineering experience only. Do not treat it as a source-code index or a replacement for tests.

If MCP tools are unavailable, use the CLI fallback: `uv run mem ...`.
<!-- engram:end -->
