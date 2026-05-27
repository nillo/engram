# Engram

Package name: `@proofofwork/engram`

Engram is a local-first cognitive memory runtime for black-box LLM coding
agents.

It is not a chat-history summarizer and it is not a codebase indexer. Engram
stores the experience around work: failures, decisions, rejected approaches,
fixes, proof tests, source tags, evidence, lifecycle state, and recall traces.
Before the next agent action, it compiles a small working-memory packet so the
LLM gets the right prior experience without resending the whole conversation.

Think of it as a small engineering brain in front of the model. The LLM still
does the reasoning and code generation, but Engram handles the memory discipline
that a stateless model does not have: what to write down, what needs review,
what was already disproven, what should be recalled now, and what should stay
out of the prompt.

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
- **Smoke score plus evals:** `scripts/live_score.py` runs a temp-database smoke
  scenario, while `engram eval run` reports precision, stale suppression, decoy
  contamination, token reduction, and lesson recall metrics.

## How It Works

Engram runs a write, manage, read loop around coding-agent work:

1. **Write:** hooks, MCP tools, the CLI, or the REST API record engineering
   events such as task starts, failed commands, passing tests, rejected
   approaches, user corrections, and final outcomes.
2. **Extract:** the runtime turns those events into typed memories, file tags,
   source tags, Lesson Cards, Error Book entries, and audit records.
3. **Gate:** trusted evidence can enter active recall; weak agent inference is
   quarantined in the Memory Inbox until reviewed.
4. **Manage:** duplicates reinforce existing memories, stale records are
   archived or superseded, FTS rows stay synchronized, and link inference builds
   a small associative graph between related memories.
5. **Read:** before the next agent step, Engram activates only the relevant
   lessons, failures, warnings, decisions, files, symbols, commands, and proof
   tests for the current goal.

The output is a compact working-memory packet, not a transcript. That is the
core tradeoff: Engram gives the agent remembered experience without turning the
prompt into a full chat replay or a whole-repository index.

## What Makes It Different

Most memory tools store conversations, summaries, vectors, or code chunks.
Engram stores engineering experience with provenance and lifecycle controls.

- **Experience, not chat logs:** memories are organized around work outcomes,
  not raw conversation history.
- **Lessons, not vague summaries:** a Lesson Card captures the failure trigger,
  the wrong approach, the durable fix, and the proof test that verified it.
- **Evidence before trust:** each memory carries an evidence class, and
  low-trust inferences stay reviewable.
- **Local auditability:** mutation history, recall traces, inbox decisions, and
  replay fixtures remain in a local SQLite database.
- **Agent-neutral surface:** Claude Code, Codex, OpenCode, Cline, shell scripts,
  and custom tools can all talk to the same runtime through MCP, hooks, CLI, or
  HTTP.
- **No code-index dependency:** Engram can remember "last time this test failed,
  this fix worked" without pre-indexing the repository.

Current verification target:

```bash
uv run pytest -q
uv run python scripts/live_score.py
uv run python scripts/release_gate.py
```

Current local evidence after the pass-5 closure: `72 passed`, live score
`100 / 124`, and release gate passed. Treat `live_score.py` as a release smoke
test plus eval sanity check, not a scientific benchmark against other memory
systems.

## Architecture

```mermaid
flowchart LR
  Agent[Claude Code / Codex / OpenCode / Cline] --> Surface[Hooks / MCP / CLI / REST / TS Client]
  Surface --> Runtime[MemoryRuntime Facade]
  Runtime --> Services[Storage / Recall / Lifecycle / Lesson / Setup / Replay]
  Services --> Extract[Typed Extraction Workers]
  Extract --> Gate[Evidence + Admission Gate]
  Gate --> Active[(Active / Reinforced Memories)]
  Gate --> Inbox[(Memory Inbox)]
  Active --> Links[(Associative Links)]
  Services --> Lessons[(Lesson Cards)]
  Services --> ErrorBook[(Error Book)]
  Services --> Audit[(Mutation Audit)]
  Services --> Replay[(Replay + Eval Fixtures)]
  Links --> Recall[Activation + Ranking]
  Lessons --> Recall
  ErrorBook --> Recall
  Audit --> Integrity[Integrity Checks]
  Replay --> Integrity
  Recall --> Packet[Bounded Working-Memory Packet]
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
  Active --> Superseded: safe supersession
  Active --> Contradicted: explicit conflict
  Active --> Archived: manual/archive policy
  Reinforced --> Superseded
  Reinforced --> Archived
  Superseded --> Archived: retention policy
  Contradicted --> Archived: retention policy

  note right of Superseded
    Supersession requires stronger lexical
    and embedding agreement, is capped per
    event, and writes an event-level audit row.
  end note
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
  Agent->>Engram: prepare goal context
  Engram-->>Agent: prior lessons + warnings
  Agent->>Engram: work start
  Engram-->>Agent: session id
  Agent->>Tests: run pytest
  Tests-->>Agent: failure
  Agent->>Engram: record test_failed + file/symbol/command/test
  Agent->>Engram: record rejected approach or decision
  Agent->>Tests: run proof test
  Tests-->>Agent: pass
  Agent->>Engram: finish with fix + proof test
  Engram->>Engram: create Lesson Card + Error Book entry
  Engram->>Engram: sync FTS, audit, replay/eval state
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
  MEMORIES ||--o{ MEMORY_FEEDBACK : receives
  WORK_SESSIONS ||--o{ WORK_EVENTS : contains
  WORK_EVENTS ||--o{ LESSON_CARDS : creates
  RECALL_TRACES ||--o{ WORKSPACES : compiles
  EVAL_RUNS ||--o{ RECALL_TRACES : measures
  RUNTIME_LOCKS ||--o{ WORK_SESSIONS : serializes
```

The database is local SQLite. The default path is `.engram/engram.sqlite3`.
Embeddings and Lesson Card source IDs are stored on the memory and lesson rows
with provenance metadata. All major behavior is available through the CLI and
API.

## Product Layers

### Brain Layer

- Admission gate: duplicate memories reinforce existing records instead of
  polluting active recall.
- Evidence classes: memories are labeled by source quality.
- Lifecycle states: raw, active, reinforced, superseded, contradicted, and
  archived records are preserved with audit history.
- Intent-aware recall: hooks and tools can request skip, working-only,
  working-and-errors, or full memory packets.
- Error Book: prior failures can be returned as structured failure, cause,
  fix, proof-test, warning, and source-id entries.

### Anti-Repeat Product Layer

- Lesson Cards: durable failure -> trigger -> wrong approach -> fix -> proof
  test cards that rank above generic memories during coding work.
- Memory Inbox: weak inferred memories stay reviewable instead of entering
  active recall.
- Proof Mode: `engram eval run` produces local metrics for lesson recall, stale
  suppression, token savings, and lesson count.
- Setup/Doctor: `engram setup` and `engram doctor` make agent wiring inspectable.
- Replay: export and replay real Engram-assisted sessions as fixtures.
- Inspector: open `inspector/index.html` against a local Engram server for
  lessons, inbox, audit, eval, and packet preview.
- Integrity: `engram integrity verify` checks FTS drift, orphan links, stale
  inbox items, embedding drift, and missing mutation audit records.

### Local Core Runtime

- Explicit services: `MemoryRuntime` is now a delegating facade over service
  objects sharing a `RuntimeContext`, not a mixin stack.
- Embedding provenance: each memory records provider, model, and dimensions.
- Semantic opt-in: hash embeddings remain the deterministic default;
  sentence-transformers stay behind the `semantic` extra.
- Embedding rebuild: `engram embeddings rebuild` recomputes stored embeddings
  for the active provider.

### Integrity Hardening

- Supersession safety: corrections require stronger lexical and embedding
  agreement, are capped per event, and write an event-level audit row with
  affected memory IDs.
- Admission hardening: caller-supplied evidence metadata is ignored unless it
  comes from an internal trusted path; agent-inferred decisions, warnings,
  errors, corrections, and rejected approaches stay in RAW/Inbox.
- Cross-process safety: sleep and supersession use SQLite runtime locks in
  addition to in-process locks.
- Release proof: `engram release check` runs the release gate, including strict
  doctor, 10k benchmark, Python wheel smoke, npm smoke, TypeScript build, and
  MCP initialize.
- Inspector triage: the HTML inspector can approve, reject, or archive Memory
  Inbox items.

### Pass-5 Closure

- Schema registry: CLI argparse and MCP tool schemas are generated from one
  Pydantic-backed command registry.
- Post-commit graph work: bounded link inference runs after the write
  transaction and recall drains pending link jobs before packet assembly.
- Eval hygiene: lesson/stale/decoy metrics are ID- and relevance-based instead
  of substring-based.
- Decision extraction: casual wording like "I decided to take a break" no
  longer becomes an active engineering decision.
- Current proof: `72` pytest tests pass, `scripts/live_score.py` reports
  `100 / 124`, and `scripts/release_gate.py` passes locally.

## Quick Start

```bash
uv sync --extra dev
uv run engram init
uv run uvicorn engram.app:app --app-dir server --host 127.0.0.1 --port 8000 --reload
```

Write/update detected agent instruction files with an Engram-owned marker block:

```bash
uv run engram setup all --apply
```

`setup all` auto-detects existing instruction files in the current directory
such as `AGENTS.md`, `CLAUDE.md`, `OPENCODE.md`, or `CLINE.md`. To create a
specific agent file explicitly, pass that agent name, for example
`uv run engram setup claude --apply`.

Setup supports optional policy modes:

- `off`: no automatic hook activity.
- `advisory`: instruction-only reminders.
- `assist`: default; hooks inject context and record outcomes when available.
- `enforce`: hooks fail missing lifecycle checkpoints such as tool/stop events
  without a prepared Engram session.

```bash
uv run engram setup claude --policy assist --apply
uv run engram-hook UserPromptSubmit --agent claude-code --policy enforce
```

Global CLI wrapper:

```bash
npm install -g @proofofwork/engram
# or, from this repository
npm link ./packages/cli
engram --help
engram lessons --scope demo
engram error-book --scope demo --mode structured
engram-mcp
engram-hook UserPromptSubmit --agent claude-code
```

## Local CLI

```bash
uv run engram init
uv run engram observe "User prefers concise engineering plans" --scope demo
uv run engram observe "Maybe FragileIdea exists." --scope demo --kind assistant --actor assistant
uv run engram think "How should I answer this user?" --scope demo
uv run engram lessons --scope demo
uv run engram error-book --scope demo
uv run engram error-book --scope demo --mode structured
uv run engram inbox --scope demo
uv run engram eval run --scope demo
uv run engram setup claude
uv run engram setup all --apply
uv run engram doctor
uv run engram sleep --scope demo
```

`engram observe` defaults to `--kind user --actor user`. Use `--kind assistant`
or `--kind tool` when recording inferred agent context that should pass through
the Memory Inbox before it becomes active recall.

## Work Session Example

```bash
SESSION=$(uv run engram work start "Fix recall bug" --scope repo/engram --agent codex \
  | uv run python -c 'import json,sys; print(json.load(sys.stdin)["session_id"])')

uv run engram work record "$SESSION" test_failed \
  "Graph recall failed because link.type shadowed memory.type." \
  --file server/engram/recall_service.py \
  --symbol RecallService._expand_graph \
  --command "uv run pytest -q" \
  --test tests/test_runtime.py

uv run engram work finish "$SESSION" \
  "Fixed recall by aliasing link_type separately from memory type." \
  --file server/engram/recall_service.py \
  --test tests/test_runtime.py

uv run engram work prepare "Fix related graph recall issue" \
  --scope repo/engram \
  --file server/engram/recall_service.py \
  --symbol RecallService._expand_graph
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
- `POST /v1/fts/rebuild`: rebuild active-memory FTS rows.
- `POST /v1/embeddings/rebuild`: rebuild memory embeddings for the active provider.
- `GET /v1/integrity/verify`: verify FTS, audit, orphan, and embedding drift.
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
uv run engram-mcp
```

MCP tools:

- `engram_observe`
- `engram_think`
- `engram_start`
- `engram_prepare`
- `engram_record`
- `engram_finish`
- `engram_sleep`
- `engram_inspect`
- `engram_audit`
- `engram_trace`
- `engram_error_book`
- `engram_lessons`
- `engram_inbox`
- `engram_eval_summary`
- `engram_setup`

## Hooks

```bash
uv run engram-hook UserPromptSubmit --agent claude-code --policy assist
```

`engram-hook` reads hook JSON from stdin and normalizes prompt/tool/stop events into
Engram work sessions. See `docs/integrations/` for Claude Code, Cline,
OpenCode, and Codex examples.

## Live Score

```bash
uv run python scripts/live_score.py
```

The live score runs a temp-database smoke scenario through `engram` when it is
linked globally. It checks:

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
- integrity verification

Example shape:

```json
{
  "score": 100,
  "earned": 124,
  "total": 124,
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
uv run engram integrity verify
uv run python scripts/release_gate.py
```

The repository should be clean after removing generated caches and build
artifacts.

See `docs/audit-coverage.md` for the audit synthesis coverage matrix and
`docs/release.md` for npm/Python release steps.
