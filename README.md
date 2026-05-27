# Engram

Engram is a local-first cognitive memory runtime for black-box LLM coding
agents.

It is not a chat-history summarizer and it is not a codebase indexer. Engram
stores the experience around work: failures, decisions, rejected approaches,
fixes, proof tests, source tags, evidence, lifecycle state, and recall traces.
Before the next agent action, it compiles a small working-memory packet so the
LLM gets the right prior experience without resending the whole conversation.

## Why It Exists

Coding agents repeat expensive mistakes because most LLM calls are stateless.
The usual workaround is to resend long context, summarize chat logs, or index
the entire codebase. Engram takes a narrower path: it remembers what happened
while working and recalls only the experience that is relevant to the next
task.

This makes Engram useful when you want an agent to remember:

- a prior test failure and the exact fix that solved it
- a rejected approach the user does not want repeated
- a file, symbol, command, or test associated with a lesson
- whether a memory came from the user, a tool, an outcome, or an agent inference
- weak inferred memories that should be reviewed before active recall

## Factual Sales Points

- **No full-context resend required:** Engram compiles bounded task packets from
  stored memories, lessons, and warnings.
- **No source-code indexing:** file paths, symbols, commands, and tests are
  memory tags only. This keeps Engram separate from code retrieval products.
- **Anti-repeat by design:** Lesson Cards store failure -> trigger -> wrong
  approach -> fix -> proof test, then rank above generic memories during coding
  work.
- **Evidence-aware recall:** memories are labeled as user-stated,
  tool-observed, agent-inferred, test-proven, outcome-confirmed, or
  system-configured.
- **Reviewable memory:** weak inferred memories enter the Memory Inbox instead
  of active recall.
- **Auditable lifecycle:** memories can be raw, active, reinforced, superseded,
  contradicted, archived, pinned, and audited.
- **Agent-ready integration:** Engram exposes a REST API, Python CLI, global npm
  wrapper, MCP server, and hook adapter.
- **Proof instead of vibes:** `scripts/live_score.py` runs a temp-database smoke
  test and prints a score with checks, counts, metrics, and packet preview.

Current live-score target:

```bash
uv run python scripts/live_score.py
```

Expected result on the current implementation: `100/100` when all smoke checks
pass.

## Architecture

```mermaid
flowchart LR
  Agent[Claude Code / Codex / OpenCode / Cline] --> Hook[Hook / MCP / CLI / API]
  Hook --> Runtime[Engram Runtime]
  Runtime --> Observe[Observe Events]
  Observe --> Extract[Typed Memory Extraction]
  Extract --> Gate[Admission Gate]
  Gate --> Active[(Active Memory)]
  Gate --> Inbox[(Memory Inbox)]
  Active --> Graph[(Associative Temporal Graph)]
  Runtime --> Lessons[(Lesson Cards)]
  Runtime --> ErrorBook[(Error Book)]
  Runtime --> Replay[(Replay Fixtures)]
  Graph --> Recall[Activation + Ranking]
  Lessons --> Recall
  ErrorBook --> Recall
  Recall --> Packet[Small Working Context Packet]
  Packet --> Agent
```

Engram sits in front of the LLM. The model remains a black box; Engram manages
what remembered experience should be visible for the next step.

## Memory Lifecycle

```mermaid
stateDiagram-v2
  [*] --> Raw: weak agent inference
  [*] --> Active: user/tool/test/outcome evidence
  Raw --> Active: inbox approve
  Raw --> Archived: inbox reject/archive
  Active --> Reinforced: duplicate or repeated use
  Active --> Superseded: newer memory replaces it
  Active --> Contradicted: explicit conflict
  Active --> Archived: manual/archive policy
  Reinforced --> Superseded
  Reinforced --> Archived
```

The lifecycle avoids treating every generated statement as truth. User-stated,
tool-observed, test-proven, outcome-confirmed, and system-configured memories
can become active immediately. Low-confidence agent-inferred memory stays
reviewable.

## Coding-Agent Flow

```mermaid
sequenceDiagram
  participant User
  participant Agent
  participant Engram
  participant Tests

  User->>Agent: Fix graph recall bug
  Agent->>Engram: work start
  Engram-->>Agent: session id
  Agent->>Tests: run pytest
  Tests-->>Agent: failure
  Agent->>Engram: record test_failed + file/symbol/command/test
  Agent->>Engram: finish with fix + proof test
  Engram->>Engram: create Lesson Card + Error Book entry
  User->>Agent: Fix related recall bug
  Agent->>Engram: work prepare
  Engram-->>Agent: packet with prior failure, rejected approach, fix, proof
```

This is the core behavior Engram is built to protect: the next agent should not
walk into a known failure loop if the system already saw the mistake and fix.

## What Engram Stores

```mermaid
erDiagram
  EVENTS ||--o{ MEMORIES : extracts
  EVENTS ||--o{ WORK_EVENTS : records
  MEMORIES ||--o{ MEMORY_LINKS : relates
  MEMORIES ||--o{ MEMORY_MUTATIONS : audits
  MEMORIES ||--o{ MEMORY_INBOX : reviews
  WORK_SESSIONS ||--o{ WORK_EVENTS : contains
  WORK_EVENTS ||--o{ LESSON_CARDS : creates
  RECALL_TRACES ||--o{ WORKSPACES : compiles
  EVAL_RUNS ||--o{ EVAL_METRICS : measures
```

The database is local SQLite. The default path is `.mem/mem.sqlite3`, and all
major behavior is available through the CLI and API.

## Product Layers

### 0.2 Brain Layer

- Admission gate: duplicate memories reinforce existing records instead of
  polluting active recall.
- Evidence classes: memories are labeled by source quality.
- Lifecycle states: raw, active, reinforced, superseded, contradicted, and
  archived records are preserved with audit history.
- Intent-aware recall: hooks and tools can request skip, working-only,
  working-and-errors, or full memory packets.
- Error Book v2: prior failures can be returned as structured failure, cause,
  fix, proof-test, warning, and source-id entries.

### 0.3 Anti-Repeat Product Layer

- Lesson Cards: durable failure -> trigger -> wrong approach -> fix -> proof
  test cards that rank above generic memories during coding work.
- Memory Inbox: weak inferred memories stay reviewable instead of entering
  active recall.
- Proof Mode: `mem eval run` produces local metrics for lesson recall, stale
  suppression, token savings, and lesson count.
- Setup/Doctor: `mem setup` and `mem doctor` make agent wiring inspectable.
- Replay: export and replay real Engram-assisted sessions as fixtures.
- Inspector: open `inspector/index.html` against a local Engram server for
  lessons, inbox, audit, eval, and packet preview.

## Quick Start

```bash
uv sync --extra dev
uv run mem init
uv run uvicorn mem.app:app --app-dir server --reload
```

Write/update detected agent instruction files with an Engram-owned marker block:

```bash
uv run mem setup all --apply
```

`setup all` auto-detects existing instruction files in the current directory
such as `AGENTS.md`, `CLAUDE.md`, `OPENCODE.md`, or `CLINE.md`. To create a
specific agent file explicitly, pass that agent name, for example
`uv run mem setup claude --apply`.

Setup supports optional policy modes:

- `off`: no automatic hook activity.
- `advisory`: instruction-only reminders.
- `assist`: default; hooks inject context and record outcomes when available.
- `enforce`: hooks fail missing lifecycle checkpoints such as tool/stop events
  without a prepared Engram session.

```bash
uv run mem setup claude --policy assist --apply
uv run mem-hook UserPromptSubmit --agent claude-code --policy enforce
```

Global CLI wrapper:

```bash
npm link ./packages/cli
engram --help
engram lessons --scope demo
engram error-book --scope demo --mode structured
engram-mcp
engram-hook UserPromptSubmit --agent claude-code
```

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
uv run mem setup all --apply
uv run mem doctor
uv run mem sleep --scope demo
```

`mem observe` defaults to `--kind user --actor user`. Use `--kind assistant`
or `--kind tool` when recording inferred agent context that should pass through
the Memory Inbox before it becomes active recall.

## Work Session Example

```bash
SESSION=$(uv run mem work start "Fix recall bug" --scope repo/mem --agent codex \
  | uv run python -c 'import json,sys; print(json.load(sys.stdin)["session_id"])')

uv run mem work record "$SESSION" test_failed \
  "Graph recall failed because link.type shadowed memory.type." \
  --file server/mem/service.py \
  --symbol MemoryRuntime._expand_graph \
  --command "uv run pytest -q" \
  --test tests/test_runtime.py

uv run mem work finish "$SESSION" \
  "Fixed recall by aliasing link_type separately from memory type." \
  --file server/mem/service.py \
  --test tests/test_runtime.py

uv run mem work prepare "Fix related graph recall issue" \
  --scope repo/mem \
  --file server/mem/service.py \
  --symbol MemoryRuntime._expand_graph
```

The final command returns a working-memory packet containing the relevant
lesson, warning, source tags, and proof context.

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
- `GET /v1/doctor`: check local Engram wiring.
- `GET /v1/replay/export`: export a scope as a replay fixture.
- `POST /v1/replay/run`: replay a fixture into Engram and run eval.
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

## MCP

```bash
uv run mem-mcp
```

MCP tools:

- `mem_observe`
- `mem_think`
- `mem_start`
- `mem_prepare`
- `mem_record`
- `mem_finish`
- `mem_sleep`
- `mem_inspect`
- `mem_audit`
- `mem_trace`
- `mem_error_book`
- `mem_lessons`
- `mem_inbox`
- `mem_eval_summary`
- `mem_setup`

## Hooks

```bash
uv run mem-hook UserPromptSubmit --agent claude-code --policy assist
```

`mem-hook` reads hook JSON from stdin and normalizes prompt/tool/stop events into
Engram work sessions. See `docs/integrations/` for Claude Code, Cline,
OpenCode, and Codex examples.

## Live Score

```bash
uv run python scripts/live_score.py
```

The live score runs a temp-database smoke scenario through `engram` when it is
linked globally, or `uv run mem` as a fallback. It checks:

- Lesson Card creation
- Lesson recall in the prepared context packet
- prior failure recall
- rejected approach recall
- source tag preservation
- structured Error Book through the CLI
- eval metrics
- Memory Inbox quarantine
- doctor counts
- replay export/run

Example shape:

```json
{
  "score": 100,
  "earned": 100,
  "total": 100,
  "counts": {
    "lessons": 2,
    "inbox": 2,
    "replayed": 5,
    "error_book": 3
  }
}
```

## Positioning

Engram is deliberately narrow.

It does not try to replace code search, embeddings over a repository, or a
general long-term memory SaaS. It focuses on the layer coding agents are missing
when they repeat mistakes: local, auditable, evidence-aware experience memory.

Use Engram when you want:

- a Claude Code, Codex, OpenCode, or Cline session to remember prior engineering
  outcomes
- anti-repeat protection before a risky edit
- a small working packet instead of a full transcript resend
- replayable memory-assisted sessions for local evaluation
- local-first storage you can inspect and delete

Do not use Engram as:

- a semantic code search engine
- a replacement for tests
- a source of truth for unreviewed agent guesses
- a benchmark claim against general memory platforms without running your own
  workload

## Development Gate

```bash
uv run pytest -q
uv run python -m compileall -q server tests scripts
npm --prefix packages/ts-client install
npm --prefix packages/ts-client run build
cd packages/cli && npm pack --dry-run
uv run python scripts/live_score.py
uv run mem setup all
```

The repository should be clean after removing generated caches and build
artifacts.
