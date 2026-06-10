# CLAUDE Instructions

<!-- engram:start -->
## Engram Memory (Claude Code)

Engram is this repository's engineering memory. In assist mode the hooks do the
lifecycle work automatically: one context packet at session start, a warning
card when a tool failure matches a known lesson, and silent capture of failures
and outcomes in between. Do not re-prepare or re-inject memory yourself.

- Call `engram_record` for what hooks cannot see: decisions, rejected approaches, user corrections, and open loops.
- Before retrying a known-fragile area, check `engram_lessons` or `engram_error_book` (`mode: "structured"`).
- Use `engram_think` if the task pivots and you need fresh recall mid-session.
- Engram stores experience, not source code; it is not a code index or a substitute for tests.

CLI fallback when MCP is unavailable: `uv run engram ...`.
<!-- engram:end -->
