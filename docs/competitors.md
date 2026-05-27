# Mem Competitor Positioning

Mem should not compete as a generic memory SDK. The sharper product is a local
anti-repeat brain for coding agents.

## Differentiation

- Mem0: broad persistent memory API. Mem is narrower: engineering failure,
  correction, and fix memory across coding agents. Mem0 exposes hosted/open
  memory APIs and MCP; Mem stays local-first and opinionated around coding
  loops.
- Letta/MemGPT: stateful agent runtime. Mem stays outside the model and outside
  the agent loop as a small local brain. Optional policy modes add lifecycle
  hygiene without forcing users into a full agent runtime.
- Zep/Graphiti: temporal knowledge graph. Mem uses graph links, but prioritizes
  lesson cards and stale-memory suppression for coding workflows.
- LangGraph/LangMem: framework-native memory. Mem is agent-agnostic through
  hooks, MCP, CLI, and a TypeScript client.
- LlamaIndex memory: application/framework memory over chat history, extracted
  facts, vector stores, and RAG blocks. Mem's narrow bet is anti-repeat
  engineering memory rather than a general retrieval framework.
- Cursor/Continue/codebase memory tools: codebase indexing and semantic code
  search. Mem deliberately avoids code indexing; files, commands, tests, and
  symbols are tags over experience.
- RepoRecall 0.7.1: local codebase memory, intent-routed retrieval, generated
  wiki/business pages, architecture lens, MCP tools, and file selection over an
  indexed repository. Mem is complementary by design: it stores what agents
  learned, failed, corrected, and proved across sessions. RepoRecall answers
  "what code should I read?"; Mem answers "what should the agent remember before
  it acts?"

## Policy Layer

Mem now has optional policy modes:

- `off`: no automatic hook activity.
- `advisory`: instruction-only reminders.
- `assist`: default; hooks inject context and record outcomes when available.
- `enforce`: hook checkpoints fail when required memory state is missing.

This is a product differentiator only if kept narrow. The policy layer enforces
memory lifecycle hygiene, not arbitrary agent behavior and not codebase
indexing.

## Killer Test

Mem is working if a fresh Claude Code, Codex, OpenCode, or Cline session:

1. Recalls the right Lesson Card before repeating a known failed approach.
2. Avoids contradicted or superseded memories.
3. Sends far fewer tokens than raw prior context.
4. Works without indexing the repo.
