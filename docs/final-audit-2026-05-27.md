# Engram v0.10 Pass-5 Final Audit Report

Date: 2026-05-27

## Result

Engram v0.10 covers the pass-5 audit checklist as a single-user local-first coding-agent memory runtime. The critical correctness issues from the re-audit were fixed and regression-tested. The release gate passes. v0.10 adds the learning-core and context-efficiency layers on top of that closure: recall-time decay, outcome-weighted Lesson Card utility, provider-independent context stats, onboarding packets, fragility reports, lesson packs, and benchmark gates.

Engram remains intentionally scoped as an engineering experience memory layer, not a codebase index, chat-log archive, hosted team product, or million-memory database.

## Fixed Since The Re-Audit

- Hook regex bug: fixed double-escaped pytest pass/fail regexes in `server/engram/hook_adapter.py`.
- Threaded transactions: guarded SQLite execute/query/transaction paths with an `RLock`; nested `Database.transaction()` remains depth-aware.
- API hardening: verified bearer token, rate limit, CORS preflight, request-size limit, `/health`, `/ready`, no-store/security headers, and trusted setup gating.
- FTS drift: repaired local store drift and kept lifecycle sync plus `engram fts rebuild` / `engram integrity verify`.
- Evidence regression: duplicate memory reinforcement now preserves the strongest evidence class.
- Admission bypass: agent-inferred memories now enter RAW/Inbox review even if extracted as decisions or warnings.
- Link overreach: update/contradiction link inference now requires explicit intent plus stronger token overlap.
- Eval metrics: decoy and stale metrics now use selected memory IDs, not substring matching; semantic decoys exclude structural tag nodes.
- MCP schema drift: work tools expose `metadata`; setup exposes `target_dir`.
- CLI bad IDs: missing memory/trace IDs now exit non-zero with stderr instead of printing `null`.
- Naming consistency: public docs and setup output use Engram, `engram`, `engram-mcp`, and `engram-hook`; npm packages use `@proofofwork/engram` and `@proofofwork/engram-client`.
- Integration examples: Codex TOML and OpenCode/Cline/Claude JSON examples parse successfully.
- Supersession safety: corrections require stronger agreement, are capped per event, and emit an event-level audit row with affected memory IDs.
- Schema registry: CLI argparse and MCP schemas are generated from one Pydantic-backed tool registry.
- Post-commit link inference: bounded graph linking now runs outside the write transaction.
- Pass-5 metric cleanup: stale, lesson, and decoy metrics use selected IDs and relevance predicates instead of substring contamination.
- Context metering: Claude, Codex, Cline, OpenCode, OpenAI, and generic callers receive packet size, token estimate source, selected/dropped counts, and baseline-aware savings confidence without relying on provider token APIs.

## Preserved Strengths

- Lesson Cards remain first-class schema with failure, trigger, fix, proof tests, source files, commands, and lifecycle.
- Evidence labels, lifecycle states, Memory Inbox, audit trail, replay export, and local evals remain implemented end to end.
- Runtime keeps minimal dependencies: FastAPI, Pydantic, stdlib SQLite, optional semantic embedder.
- Node global package dry-run bundles the Python runtime and exposes `engram`, `engram-mcp`, and `engram-hook`.

## Verification

- `uv run pytest -q` -> 91 passed.
- `uv run python scripts/live_score.py` -> score 100, earned 124 / total 124.
- `uv run engram bench anti-repeat --dataset benchmarks/datasets/smoke/anti_repeat.jsonl` -> score 1.0.
- `uv run engram bench longmemeval --data benchmarks/datasets/smoke/longmemeval_tiny.jsonl` -> recall_at_5 1.0.
- `uv run python scripts/release_gate.py` -> passed.
- `uv run engram integrity verify` -> ok.
- `uv run python -m compileall -q server tests scripts` -> passed.
- `npm --prefix packages/ts-client run build` -> passed.
- `cd packages/cli && npm pack --dry-run` -> passed for `@proofofwork/engram`.
- Integration JSON examples -> parsed with `uv run python -m json.tool`.
- Integration TOML examples -> parsed with Python `tomllib`.
- `npm link ./packages/cli` -> up to date.
- `engram --version` -> 0.10.0.
- `engram-mcp --version` -> 0.10.0.
- `engram-hook --version` -> 0.10.0.

## Competitive Position

Engram is differentiated by schema rigor, not by being the only memory product. The defensible pieces are evidence labels, lifecycle/Inbox, Lesson Cards tied to proof tests, policy modes, audit trail, replay, and local-first coding-agent integration without code indexing.

Closest competitors still include AgentMemory, Letta Code, ClawMem, claude-memory-compiler, claude-mem, Mem0, Zep/Graphiti, LangMem, Cognee, official MCP memory, Cline Memory Bank, and codebase indexers such as Cursor/Continue/Aider-style tools. Engram's strongest position is a black-box-agent memory layer that stores engineering experience rather than repository contents.

## Remaining Product Risks

- The architecture is no longer a 1,700-line god file. `MemoryRuntime` now delegates to injected service objects, but the runtime is still a local SQLite product rather than a hosted platform.
- Hosted/team use is still not claimed. Auth is local hardening, not multi-tenant security.
- The default embedding remains a deterministic lexical sketch. Real semantic embeddings are opt-in.
- The Engram name still has market/trademark collision risk; the package identity is scoped as `@proofofwork/engram`.
- Million-memory scale is not claimed; bounded recall/linking is suitable for local devtool scale.

## Verdict

Engram v0.10 is credible as a local single-user cognitive memory runtime for coding agents. It is not a generic memory SDK and should not market itself as a codebase indexer. Its product wedge is disciplined anti-repeat engineering memory with evidence, lifecycle, Lesson Cards, audit, replay, setup, hooks, MCP, adaptive recall, provider-independent context metering, onboarding, fragility reports, lesson packs, and release proof.
