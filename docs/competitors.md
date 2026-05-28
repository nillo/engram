# Engram Competitor Positioning

Engram should not compete as a generic memory SDK. The sharper product is a local
anti-repeat brain for coding agents.

Status: beta / work in progress. The runtime is release-gated as a local
single-user tool, but the API, adapters, and packaging remain pre-1.0 surfaces.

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

## Sourced Market Facts

Checked on 2026-05-28 from primary project pages and papers:

- [Mem0](https://github.com/mem0ai/mem0) positions itself as a universal memory
  layer for AI agents, ships open-source and hosted paths, and documents SDK,
  CLI, MCP/agent, cloud, and self-hosted usage. The Mem0 paper reports lower
  p95 latency and more than 90% token-cost savings versus full-context methods
  on long-dialogue memory evaluations:
  [arXiv:2504.19413](https://arxiv.org/abs/2504.19413).
- [Graphiti](https://github.com/getzep/graphiti) is Zep's open-source temporal
  context graph engine. Its core model is entities, facts/relationships with
  temporal validity windows, episodes/provenance, and custom ontology types.
  Zep's paper reports temporal-knowledge-graph memory gains on DMR and
  LongMemEval-style enterprise memory tasks:
  [arXiv:2501.13956](https://arxiv.org/abs/2501.13956).
- [Letta Code](https://docs.letta.com/letta-code/memory) is a memory-first
  coding-agent runtime. Its docs describe durable agent memory, self-edited
  memory, `/remember`, `/doctor`, MemFS, and periodic sleep-time reflection
  subagents.
- [AgentMemory](https://github.com/rohitg00/agentmemory) is a direct
  coding-agent memory entrant with hook/MCP/REST positioning, broad agent
  compatibility, benchmark claims, and a "remember everything" product story.
- [MCP server-memory](https://github.com/modelcontextprotocol/servers/tree/main/src/memory)
  is the official/reference-style local knowledge-graph memory server, built
  around entities, relations, observations, search, and graph reads.

These facts make Engram's positioning constraint clear: it should not claim to
be the best general memory platform. It should claim the narrower thing it is
built and tested for: governed anti-repeat engineering memory that reduces
context waste for coding agents without indexing source code.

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

The market gap is proof, not another feature list. Engram can already compare
itself against `full-history`, `no-memory`, optional Mem0, and any competitor
that implements the subprocess adapter protocol. The first named result is now
checked in at `benchmarks/results/mem0-smoke-local/results.json`: Engram scores
`1.0` and local raw Mem0 scores `0.9` on the committed anti-repeat smoke
dataset. That supports the narrow Lesson Card claim, not a broad claim against
hosted Mem0, Mem0 with LLM extraction, Zep, AgentMemory, or Letta. The strongest
launch path remains one published anti-repeat dataset, one external result file
per competitor, and one short demo where Engram prevents a repeat coding-agent
failure without indexing the repository.

## Current v0.10 Proof Boundary

Engram now has a stronger local proof loop than it had during the early audits:
91 tests pass, the release gate builds Python and npm artifacts, anti-repeat
score is `1.0` on the committed smoke dataset, and the LongMemEval-style adapter
reports `recall_at_5=1.0` on the tiny fixture. This is enough to claim the local
anti-repeat workflow is functional and regression-gated.

It is enough to claim Engram beats local raw Mem0 on this one checked-in
anti-repeat smoke run by preserving the rejected-approach signal. It is still
not enough to claim Engram beats Mem0 generally, or Zep, AgentMemory, or Letta,
without generated results on the same dataset. Engram's killer feature is
narrower and defensible now: governed Lesson Cards with proof tests, evidence
gates, lifecycle/audit, decay, outcome weighting, provider-independent context
metering, onboarding, fragility, lesson packs, and benchmark adapters, all
without indexing the codebase.
