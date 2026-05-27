# Engram Competitor Positioning

Engram should not compete as a generic memory SDK. The sharper product is a local
anti-repeat brain for coding agents.

## Differentiation

```mermaid
flowchart LR
  subgraph Retrieval["Codebase retrieval"]
    Cursor[Cursor / Continue / Aider maps]
    RepoRecall[RepoRecall]
  end
  subgraph Runtime["Agent runtimes"]
    Letta[Letta Code / MemGPT]
    LangMem[LangGraph / LangMem]
  end
  subgraph Generic["General memory platforms"]
    Mem0[Mem0]
    Zep[Zep / Graphiti]
  end
  subgraph EngramZone["Engram wedge"]
    Engram[Local anti-repeat engineering memory]
  end
  CodeNeed[What code should I inspect?]
  ExperienceNeed[What should the agent remember before it acts?]
  GenericNeed[What user/project facts should persist?]

  Cursor --> CodeNeed
  RepoRecall --> CodeNeed
  Mem0 --> GenericNeed
  Zep --> GenericNeed
  Letta --> ExperienceNeed
  LangMem --> GenericNeed
  Engram --> ExperienceNeed
```

- Mem0: broad persistent memory API. Engram is narrower: engineering failure,
  correction, and fix memory across coding agents. Mem0 exposes hosted/open
  memory APIs and MCP; Engram stays local-first and opinionated around coding
  loops.
- Letta/MemGPT: stateful agent runtime. Engram stays outside the model and outside
  the agent loop as a small local brain. Optional policy modes add lifecycle
  hygiene without forcing users into a full agent runtime.
- Zep/Graphiti: temporal knowledge graph. Engram uses graph links, but prioritizes
  lesson cards and stale-memory suppression for coding workflows.
- LangGraph/LangMem: framework-native memory. Engram is agent-agnostic through
  hooks, MCP, CLI, and a TypeScript client.
- LlamaIndex memory: application/framework memory over chat history, extracted
  facts, vector stores, and RAG blocks. Engram's narrow bet is anti-repeat
  engineering memory rather than a general retrieval framework.
- Cursor/Continue/codebase memory tools: codebase indexing and semantic code
  search. Engram deliberately avoids code indexing; files, commands, tests, and
  symbols are tags over experience.
- RepoRecall 0.7.1: local codebase memory, intent-routed retrieval, generated
  wiki/business pages, architecture lens, MCP tools, and file selection over an
  indexed repository. Engram is complementary by design: it stores what agents
  learned, failed, corrected, and proved across sessions. RepoRecall answers
  "what code should I read?"; Engram answers "what should the agent remember before
  it acts?"

## Policy Layer

Engram now has optional policy modes:

- `off`: no automatic hook activity.
- `advisory`: instruction-only reminders.
- `assist`: default; hooks inject context and record outcomes when available.
- `enforce`: hook checkpoints fail when required memory state is missing.

This is a product differentiator only if kept narrow. The policy layer enforces
memory lifecycle hygiene, not arbitrary agent behavior and not codebase
indexing.

## Killer Test

Engram is working if a fresh Claude Code, Codex, OpenCode, or Cline session:

1. Recalls the right Lesson Card before repeating a known failed approach.
2. Avoids contradicted or superseded memories.
3. Sends far fewer tokens than raw prior context.
4. Works without indexing the repo.

## Current Release Claim

Engram should be marketed as a hardened local npm/Python devtool, not a hosted
team memory platform. The defensible claim is schema-governed anti-repeat
engineering memory with evidence labels, lifecycle state, Lesson Cards, local
integrity checks, bounded supersession, anti-spoof admission gates, release
benchmarks, embedding provenance, and compatibility across black-box coding
agents.

Engram is not a guaranteed "killer app" by category alone. The category is
crowded. Its strongest wedge is that it combines evidence classes, Memory Inbox,
Lesson Cards tied to proof tests, audit/replay, policy modes, and no code
indexing in one local runtime. That can be a killer workflow for users whose
main pain is agents repeating engineering mistakes; it is not trying to beat
general memory SaaS, code search, or full agent runtimes on their own terrain.
