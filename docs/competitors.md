# Mem Competitor Positioning

Mem should not compete as a generic memory SDK. The sharper product is a local
anti-repeat brain for coding agents.

## Differentiation

- Mem0: broad persistent memory API. Mem is narrower: engineering failure,
  correction, and fix memory across coding agents.
- Letta/MemGPT: stateful agent runtime. Mem stays outside the model and outside
  the agent loop as a small local brain.
- Zep/Graphiti: temporal knowledge graph. Mem uses graph links, but prioritizes
  lesson cards and stale-memory suppression for coding workflows.
- LangGraph/LangMem: framework-native memory. Mem is agent-agnostic through
  hooks, MCP, CLI, and a TypeScript client.
- RepoRecall: codebase context and code retrieval. Mem stores experience only
  and deliberately does not index source code.

## Killer Test

Mem is working if a fresh Claude Code, Codex, OpenCode, or Cline session:

1. Recalls the right Lesson Card before repeating a known failed approach.
2. Avoids contradicted or superseded memories.
3. Sends far fewer tokens than raw prior context.
4. Works without indexing the repo.

