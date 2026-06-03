# @proofofwork/engram

**Local-first, anti-repeat engineering memory for coding agents** — Claude Code, Codex, Cline, and OpenCode.

Engram is an external cognitive runtime that lets a fresh agent session recall the right *lesson* before it repeats a known failure: evidence-classed memories, lifecycle governance, Lesson Cards tied to proof tests, and a review inbox that quarantines weak inferences. It is **not** a code index and **not** a chat summarizer — it stores engineering *experience*, locally, in a single SQLite file.

## Requirements

This npm package is a thin launcher around a bundled Python runtime, so you need:

- **Node.js ≥ 18** (to run the `engram` / `engram-mcp` / `engram-hook` shims)
- **Python ≥ 3.12** on `PATH`
- **[uv](https://docs.astral.sh/uv/)** (recommended). If `uv` is not installed, the launcher falls back to `python3`.

## Install

```bash
npm install -g @proofofwork/engram
engram --version
```

## Quickstart

```bash
# Wire Engram into your agent's instruction + hook files (writes CLAUDE.md / AGENTS.md, etc.)
engram setup --agent claude

# Verify the local store
engram integrity verify

# Inspect recalled engineering lessons for a scope
engram lessons --scope "$(basename "$PWD")"
```

The store lives at `.engram/engram.sqlite3` in your project. Nothing is sent off-machine.

### MCP server

Expose Engram to an MCP-capable client by pointing it at the `engram-mcp` binary:

```json
{
  "mcpServers": {
    "engram": { "command": "engram-mcp" }
  }
}
```

### Hook adapter

`engram-hook` reads a hook event payload on stdin and records/recalls engineering memory. See the integration examples in the main repository for Claude Code / Codex / Cline settings.

## Documentation

Full docs, architecture, and benchmarks: <https://github.com/proofofwork-agency/engram>.

## License

MIT — see [LICENSE](https://github.com/proofofwork-agency/engram/blob/master/LICENSE).
