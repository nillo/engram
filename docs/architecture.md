# Engram Architecture

Engram is an external cognitive runtime. The LLM remains a stateless black box;
Engram provides persistent memory, attention, recall, and consolidation.

Status: beta / work in progress. The architecture is intentionally local-first
and single-user in v0.10; hosted/team production is outside the current claim.

```mermaid
flowchart TD
  subgraph Agents["Black-box coding agents"]
    Claude[Claude Code]
    Codex[Codex]
    OpenCode[OpenCode]
    Cline[Cline]
  end

  subgraph Surfaces["Integration surfaces"]
    Hooks[Hook adapter]
    MCP[MCP server]
    CLI[Python CLI / npm wrapper]
    REST[FastAPI REST]
    TS[TypeScript client]
  end

  subgraph Runtime["Engram runtime"]
    Facade[MemoryRuntime facade]
    Storage[StorageService]
    Recall[RecallService]
    Meter[ContextMeter]
    Lifecycle[LifecycleService]
    Lesson[LessonService]
    Replay[ReplayService]
    Bench[Benchmark adapters]
    Setup[SetupService]
    Registry[Tool registry]
  end

  subgraph Store["Local SQLite store"]
    Events[(events)]
    Memories[(memories)]
    FTS[(memories_fts)]
    Links[(memory_links)]
    Lessons[(lesson_cards)]
    LessonFeedback[(lesson_feedback)]
    Inbox[(memory_inbox)]
    Audit[(memory_mutations)]
    Locks[(runtime_locks)]
  end

  Agents --> Surfaces
  Surfaces --> Facade
  Facade --> Storage
  Facade --> Recall
  Facade --> Lifecycle
  Facade --> Lesson
  Facade --> Replay
  Facade --> Bench
  Facade --> Setup
  Registry --> CLI
  Registry --> MCP
  Storage --> Events
  Storage --> Memories
  Storage --> FTS
  Storage --> Links
  Lifecycle --> Memories
  Lifecycle --> Audit
  Lesson --> Lessons
  Lesson --> LessonFeedback
  Lesson --> Inbox
  Recall --> Memories
  Recall --> FTS
  Recall --> Links
  Recall --> Lessons
  Recall --> Meter
  Meter --> Traces[(context_stats)]
  Replay --> Events
  Bench --> CLI
  Bench --> Mem0[Mem0]
  Bench --> External[Subprocess competitors]
  Facade --> Locks
```

## Memory Subsystems

- Sensory memory: event intake, noise filtering, entity/task extraction.
- Working memory: active goal, constraints, open loops, selected memories.
- Episodic memory: timestamped experiences and outcomes.
- Semantic memory: stable facts, preferences, decisions, and entities.
- Procedural memory: reusable methods, commands, habits, and lessons.
- Adaptive attention: recall-time decay and outcome-weighted reinforcement
  promote fresh/proven context while letting stale generic context fade.
- Prospective onboarding: project and file packets surface "what tends to go
  wrong here" before the agent starts work.
- Associative graph: typed links that let recall spread beyond vector matches.
- Sleep: offline consolidation, deduplication, promotion, and contradiction checks.

## Write, Manage, Read Loop

```mermaid
sequenceDiagram
  participant Agent
  participant Surface as Hook/MCP/CLI/API
  participant Runtime as Engram Runtime
  participant Gate as Evidence Gate
  participant DB as SQLite Store
  participant Recall as Recall Compiler
  participant Meter as Context Meter

  Agent->>Surface: start / observe / record / finish
  Surface->>Runtime: normalized engineering event
  Runtime->>Gate: extract candidate memories
  Gate->>DB: active, raw, inbox, lesson, audit rows
  Runtime->>DB: post-commit link inference
  Agent->>Surface: prepare next goal
  Surface->>Recall: goal + scope + file/test/symbol tags
  Recall->>DB: active memories, Lesson Cards, Error Book
  Recall->>Meter: packet + optional baseline
  Meter-->>Recall: context_stats + savings confidence
  Recall-->>Agent: bounded packet + out-of-band stats
```

## Governance

Engram keeps raw events immutable and treats extracted memories as governed
derived state. Every derived memory carries:

- evidence class: user-stated, tool-observed, agent-inferred, test-proven,
  outcome-confirmed, or system-configured.
- lifecycle state: raw, active, reinforced, superseded, contradicted, or
  archived.
- content hash: used by the admission gate to reinforce duplicates.
- audit trail: every create, reinforce, pin, archive, supersede, or contradict
  mutation is written to `memory_mutations`.

Recall only uses active and reinforced memories by default. Raw memories remain
inspectable but do not enter the LLM packet unless promoted later. Superseded,
contradicted, and archived memories are preserved for audit but excluded from
normal activation.

## Intent-Aware Recall

Engram compiles different packets depending on task intent:

- `skip`: no memories.
- `working_only`: current work, warnings, decisions, commands, files, tests,
  fixes, and open loops.
- `working_and_errors`: working memory plus prior errors, facts, preferences,
  and skills.
- `full`: all active/reinforced memory types under the token budget.

Hooks infer intent from the agent event when possible; API, CLI, MCP, and TS
clients may pass it explicitly.

## Provider-Independent Context Metering

Engram reports context efficiency without depending on model-provider usage
APIs. `ContextMeter` measures the packet Engram produced, estimates tokens using
a coder/provider profile (`claude`, `codex`, `cline`, `opencode`, `openai`, or
`generic`), and labels savings confidence:

- `measured`: caller supplied an observed token baseline.
- `estimated`: caller supplied baseline text that Engram estimated locally.
- `unavailable`: no honest baseline exists.

The meter never guesses hidden Claude/Codex precontext. `context_stats` lives in
workspace responses and recall traces; it is not injected into the LLM prompt by
default.

## V1 Deliberate Limits

The local core is deterministic by default. It uses local scoring, lexical extraction, FTS, deterministic
hash embeddings, graph expansion, and token budgeting. Learned controllers can be
added after benchmark data exists.

Engram adds governance and lifecycle mechanics, not a learned controller and not
a source-code index.

## Product Layer

Engram's product wedge is anti-repeat engineering memory:

- Lesson Cards turn failures, rejected approaches, fixes, and proof tests into
  compact warnings that rank above generic memories.
- Outcome feedback updates memory and Lesson Card utility after work finishes,
  giving the ranker a closed loop without training the LLM.
- Onboarding packets and fragility reports expose the most useful prior lessons,
  commands, tests, and risky files for the current scope.
- Lesson packs export/import reviewed anti-repeat knowledge without moving chat
  logs or source-code indexes.
- Memory Inbox keeps low-confidence inferred memories out of active recall until
  approved.
- Proof Mode uses local replay/eval runs to measure lesson recall, stale-memory
  suppression, and token savings.
- Context stats show selected memories, dropped candidates, packet size, and
  savings confidence across Claude Code, Codex, OpenCode, Cline, MCP, CLI, REST,
  and the TypeScript client.
- Setup/Doctor surfaces make Claude Code, Codex, OpenCode, and Cline wiring
  inspectable.
- Replay export keeps dogfooding data portable without indexing source code.
- Benchmark adapters compare Engram against local baselines, optional Mem0, and
  subprocess competitors with Engram-owned scoring.

## Production Runtime

Engram keeps the `MemoryRuntime` facade and delegates implementation to focused
internal services: runtime API, storage, recall, lifecycle, lessons, setup,
replay, and utilities. The public API, CLI, MCP tools, and hook behavior remain
compatible.

Integrity verification covers FTS drift, orphan links, stale inbox rows,
embedding drift, and missing mutation audit records. `sleep()` consolidation is
serialized through SQLite runtime locks and runs inside a transaction.

The FastAPI surface exposes `/health` for liveness and `/ready` for readiness.
When bearer auth is enabled, `/ready` and all non-health endpoints require the
token. Responses include no-store/security headers, mutating endpoints are
rate-limited, and oversized requests are rejected before route handlers run.
The release gate checks built artifacts so local databases, vector stores,
caches, env files, keys, and runtime state cannot ship accidentally.

The invariant remains unchanged: files, commands, tests, and symbols are tags
over experience. Engram does not crawl, parse, embed, or index repository contents.

## Local Core Runtime

The public `MemoryRuntime` facade delegates to explicit service objects that
share a `RuntimeContext` containing the database, embedder, workers, and locks.
This keeps CLI/API/MCP compatibility while making service boundaries inspectable
and testable.

Engram records embedding provenance on every memory: provider, model, and
dimension count. The default embedder remains a deterministic lexical sketch.
Semantic embeddings are opt-in through the `semantic` extra. Recall ignores
stale stored vectors whose provenance does not match the active embedder and
falls back to lexical/FTS signals until `engram embeddings rebuild` is run.

## Integrity Runtime

Engram hardens the trust boundary around the memory store. Caller metadata can
no longer self-promote evidence class, and agent-inferred high-risk memory types
remain RAW until reviewed. Supersession now requires stronger semantic and
lexical agreement, caps the number of affected memories per event, and writes an
event-level mutation row listing affected memory IDs.

Runtime operations that mutate broad memory state use SQLite-backed lock rows in
addition to local process locks. This is still a local SQLite design, not a
hosted multi-tenant architecture, but it prevents common CLI/API/MCP races on the
same database file.

Release proof now includes a strict doctor check, 10k benchmark, 100k-memory
production stress gate, Python wheel install smoke, npm packed install smoke,
TypeScript client build, MCP initialize smoke, replay determinism, and hook-loop
integration coverage.

## Current Verification

The pass-5 closure is verified locally with:

```bash
uv run pytest -q
uv run python scripts/live_score.py
uv run python scripts/stress_gate.py
uv run python scripts/release_gate.py
```

Latest recorded results: `92 passed`, live score `100 / 124`, anti-repeat
benchmark score `1.0`, LongMemEval-style `recall_at_5=1.0`, 100k production
stress gate passed, and release gate passed. Remaining risks are external product risks: npm scope access,
name/trademark collision checks, and validation with users outside the original
development loop.
