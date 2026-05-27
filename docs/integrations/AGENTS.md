# Mem Instructions for Codex

For non-trivial coding tasks, prepare memory before planning or editing:

```bash
mem work prepare "<goal>" --scope "<workspace>/<repo>"
```

Record durable engineering events with `mem work record`: decisions, rejected
approaches, failed commands, test results, user corrections, file references,
and remaining open loops.

Before final response, commit the outcome with `mem work finish`. Use MCP tools
when available; use the CLI fallback when MCP is unavailable.

For known failure loops, inspect `mem lessons` and `mem_error_book` in
structured mode. If a memory looks stale, inspect it with `mem memory <id>` or
`mem_inspect`, check `mem audit --memory-id <id>`, and review `mem inbox`.

Use Mem for engineering experience. Do not treat it as a codebase index.
