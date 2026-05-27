# Engram

Engram is a local-first cognitive memory runtime for black-box LLM agents.

It is not a chat-history summarizer. It stores raw experience, extracts typed
memories, links them into an associative temporal graph, activates relevant
memory for a task, and compiles a small working context packet for the LLM.
Engram does not index source code. File paths, symbols, commands, and tests are
memory tags only.

## 0.2 Brain Layer

- Admission gate: duplicate memories reinforce existing records instead of
  polluting active recall.
- Evidence classes: memories are labeled as user-stated, tool-observed,
  agent-inferred, test-proven, outcome-confirmed, or system-configured.
- Lifecycle states: raw, active, reinforced, superseded, contradicted, and
  archived memories are preserved with audit history.
- Intent-aware recall: hooks and tools can request skip, working-only,
  working-and-errors, or full memory packets.
- Error Book v2: prior failures can be returned as structured failure, cause,
  fix, proof-test, warning, and source-id entries.

## 0.3 Anti-Repeat Product Layer

- Lesson Cards: durable failure -> trigger -> wrong approach -> fix -> proof
  test cards that rank above generic memories during coding work.
- Memory Inbox: weak inferred memories stay reviewable instead of entering
  active recall.
- Proof Mode: `mem eval run` produces local metrics for lesson recall, stale
  suppression, token savings, and lesson count.
- Setup/Doctor: `mem setup` and `mem doctor` make agent wiring inspectable.
- Replay: export and replay real Mem-assisted sessions as fixtures.
- Inspector: open `inspector/index.html` against a local Mem server for lessons,
  inbox, audit, eval, and packet preview.

## Run

```bash
uv sync --extra dev
uv run uvicorn mem.app:app --app-dir server --reload
```

## Global CLI

```bash
npm link ./packages/cli
engram --help
engram lessons --scope demo
engram-mcp
engram-hook UserPromptSubmit --agent claude-code
```

## Core API

- `POST /v1/observe`: ingest raw events and extract typed memories.
- `POST /v1/think`: activate memory and compile a bounded workspace.
- `POST /v1/commit`: write LLM/tool outcomes back into memory.
- `POST /v1/sleep`: consolidate duplicates and repeated experience.
- `GET /v1/memories/{id}`: inspect evidence and lifecycle for one memory.
- `PATCH /v1/memories/{id}`: pin, unpin, archive, reinforce, supersede, or
  contradict a memory.
- `GET /v1/audit`: inspect memory mutation history.
- `GET /v1/lessons`: inspect anti-repeat Lesson Cards.
- `GET /v1/inbox`: inspect pending memory-review items.
- `PATCH /v1/inbox/{id}`: approve, reject, or archive review items.
- `POST /v1/evals/run`: run local Proof Mode metrics.
- `POST /v1/setup`: generate agent setup commands and config paths.
- `GET /v1/doctor`: check local Mem wiring.
- `GET /v1/replay/export`: export a scope as a replay fixture.
- `POST /v1/replay/run`: replay a fixture into Mem and run eval.
- `POST /v1/work/start`: start an engineering work session.
- `POST /v1/work/event`: record a coding-agent work event.
- `POST /v1/work/prepare`: compile an engineering working-memory packet.
- `POST /v1/work/finish`: store the task outcome.
- `GET /v1/workspace/{id}`: inspect a compiled workspace.
- `GET /v1/trace/{id}`: inspect recall decisions.
- `GET /v1/memories`: inspect stored memories.
- `GET /v1/error-book`: read prior failures, warnings, and corrections. Pass
  `mode=structured` for Error Book v2 entries.
- `GET /v1/wiki`: list compiled wiki pages.

## Local CLI

```bash
uv run mem init
uv run mem observe "User prefers concise engineering plans" --scope demo
uv run mem observe "Maybe FragileIdea exists." --scope demo --kind assistant --actor assistant
uv run mem think "How should I answer this user?" --scope demo
uv run mem lessons --scope demo
uv run mem error-book --scope demo
uv run mem error-book --scope demo --mode structured
uv run mem inbox --scope demo
uv run mem eval run --scope demo
uv run mem setup claude
uv run mem doctor
uv run mem sleep --scope demo
```

`mem observe` defaults to `--kind user --actor user`. Use `--kind assistant`
or `--kind tool` when recording inferred agent context that should pass through
the Memory Inbox before it becomes active recall.

## Live Score

```bash
uv run python scripts/live_score.py
```

The live score runs a temp-database smoke scenario through `engram` when it is
linked globally, or `uv run mem` as a fallback. It checks Lesson Cards, Error
Book, inbox quarantine, eval metrics, doctor counts, and replay.

## MCP

```bash
uv run mem-mcp
```

MCP tools: `mem_start`, `mem_prepare`, `mem_record`, `mem_finish`, `mem_sleep`,
`mem_inspect`, `mem_audit`, `mem_trace`, `mem_error_book`, `mem_lessons`,
`mem_inbox`, `mem_eval_summary`, and `mem_setup`.

## Hooks

```bash
uv run mem-hook UserPromptSubmit --agent claude-code
```

`mem-hook` reads hook JSON from stdin and normalizes prompt/tool/stop events into
Mem work sessions. See `docs/integrations/` for Claude Code, Cline, OpenCode,
and Codex examples.
