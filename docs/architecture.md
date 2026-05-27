# Mem Architecture

Mem is an external cognitive runtime. The LLM remains a stateless black box;
Mem provides persistent memory, attention, recall, and consolidation.

```text
observe event
-> sensory worker
-> episodic / semantic / procedural workers
-> graph worker
-> activation worker
-> workspace compiler
-> LLM caller
-> commit outcome
-> sleep consolidation
```

## Memory Subsystems

- Sensory memory: event intake, noise filtering, entity/task extraction.
- Working memory: active goal, constraints, open loops, selected memories.
- Episodic memory: timestamped experiences and outcomes.
- Semantic memory: stable facts, preferences, decisions, and entities.
- Procedural memory: reusable methods, commands, habits, and lessons.
- Associative graph: typed links that let recall spread beyond vector matches.
- Sleep: offline consolidation, deduplication, promotion, and contradiction checks.

## 0.2 Governance

Mem 0.2 keeps raw events immutable and treats extracted memories as governed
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

Mem compiles different packets depending on task intent:

- `skip`: no memories.
- `working_only`: current work, warnings, decisions, commands, files, tests,
  fixes, and open loops.
- `working_and_errors`: working memory plus prior errors, facts, preferences,
  and skills.
- `full`: all active/reinforced memory types under the token budget.

Hooks infer intent from the agent event when possible; API, CLI, MCP, and TS
clients may pass it explicitly.

## V1 Deliberate Limits

V1 is deterministic. It uses local scoring, lexical extraction, FTS, deterministic
hash embeddings, graph expansion, and token budgeting. Learned controllers can be
added after benchmark data exists.

0.2 keeps that limit. It adds governance and lifecycle mechanics, not a learned
controller and not a source-code index.

## 0.3 Product Layer

Mem's product wedge is anti-repeat engineering memory:

- Lesson Cards turn failures, rejected approaches, fixes, and proof tests into
  compact warnings that rank above generic memories.
- Memory Inbox keeps low-confidence inferred memories out of active recall until
  approved.
- Proof Mode uses local replay/eval runs to measure lesson recall, stale-memory
  suppression, and token savings.
- Setup/Doctor surfaces make Claude Code, Codex, OpenCode, and Cline wiring
  inspectable.
- Replay export keeps dogfooding data portable without indexing source code.

The invariant remains unchanged: files, commands, tests, and symbols are tags
over experience. Mem does not crawl, parse, embed, or index repository contents.
