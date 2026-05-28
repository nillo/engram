# Engram Audit Coverage

This document maps the full audit synthesis to the v0.10 implementation.

## Current Status

The pass-5 engineering audit list is closed from a runtime-correctness
standpoint. The remaining work is external product validation, not a known
runtime blocker: npm scope access, name/trademark collision review, and testing
with users outside the original development loop.

Latest local verification:

```bash
uv run pytest -q                 # 92 passed
uv run python scripts/live_score.py  # score 100 / 124
uv run engram bench anti-repeat --dataset benchmarks/datasets/smoke/anti_repeat.jsonl # score 1.0
uv run engram bench longmemeval --data benchmarks/datasets/smoke/longmemeval_tiny.jsonl # recall_at_5 1.0
uv run engram bench compare --system engram,external --adapter-command "<fixture>" # adapter protocol ok
uv run python scripts/stress_gate.py # 100k memories + drift/hooks/sleep integrity passed
uv run python scripts/release_gate.py # passed
```

## Covered

- `service.py` god class: covered. `MemoryRuntime` is now a thin facade and the runtime logic is split into runtime API, storage, recall, lifecycle, lesson, setup, replay, and utility services.
- `service.py` costume risk: covered. `MemoryRuntime` no longer inherits service mixins; it delegates to explicit service objects through `RuntimeContext`.
- Misleading embedding claim: covered. The default `HashEmbedding` is documented as a deterministic lexical sketch, semantic embeddings are opt-in through the `Embedder` protocol, and stored memories carry embedding provenance.
- Transactions and FTS drift: covered. SQLite writes use transaction support, `busy_timeout=30000` plus bounded busy retries, lifecycle transitions sync FTS, and `engram integrity verify` detects stale/missing FTS rows.
- Production stress: covered. `scripts/stress_gate.py` verifies a 100k-memory
  resident store, long-running lifecycle drift, concurrent hook writes, repeated
  sleep/consolidation cycles, and final integrity.
- API hardening: covered for local production. Bearer auth, request-size limits, CORS allowlist, mutating endpoint rate limits, unauthenticated `/health`, protected `/ready`, no-store/security headers, and trusted setup gating are implemented and tested.
- Broken npm distribution: covered. `@proofofwork/engram` bundles the Python runtime during `npm pack`, and temp global install smoke tests verify `engram` and `engram-mcp`.
- Naming consistency: covered. Public product naming is Engram; npm packages use the `@proofofwork` scope, and Engram names are used for CLI, MCP tools, environment variables, and setup output.
- `live_score.py` overclaim: covered. README now calls it a smoke score; eval metrics include precision, decoy contamination, stale suppression, token reduction, and lesson recall.
- Supersession over-fire: covered. Supersession is type-aware and no longer triggers on broad negation plus tiny lexical overlap.
- Silent link/inbox failures: covered. Those paths now record diagnostics instead of swallowing failures.
- Concurrent `sleep()`: covered for a local process through transaction scope and a runtime lock.
- Hook pass/fail substring pollution: covered. Hook classification uses exit code and test-summary patterns before content words.
- Hook regex regression: covered. Pytest pass/fail regexes use real word boundaries and have direct tests.
- Threaded transaction depth: covered. Database execution, query, and transaction paths are guarded by an `RLock`.
- Evidence-class regression on duplicate hash: covered. Duplicate reinforcement preserves the strongest evidence class.
- Type-based admission bypass: covered. Agent-inferred memories now enter RAW/Inbox review even when extracted as decisions or warnings. Casual "decided" phrasing is no longer classified as a decision unless it carries an engineering decision signal.
- Weak graph updates: covered. Link inference requires explicit update intent plus three-token overlap before creating `updates` or `contradicts` links.
- Eval contamination by substring: covered. Decoy and stale metrics are computed from selected memory IDs, eval decoys are explicitly labeled instead of inferred from lesson-token overlap, and lesson relevance is based on source IDs/source events or file/test artifacts rather than shared text fragments.
- MCP schema drift: covered. Work tools expose `metadata`; setup exposes `target_dir`.
- CLI bad IDs: covered. Missing memory/trace IDs now exit non-zero with stderr instead of printing `null`.
- TS client `Promise<unknown>` problem: covered. The TS client now exposes typed core responses and Engram naming.
- Embedding drift: covered. `engram embeddings rebuild` recomputes embeddings for the active provider and integrity checks report stale provider/model/dimension metadata.
- Pass-3 supersession mass contradiction: covered. Supersession now requires 8-token overlap plus embedding similarity, caps changes at 3 memories per event, records a cap diagnostic, and writes an event-level mutation summary listing affected memory IDs.
- Pass-3 evidence spoofing: covered. Caller metadata cannot promote evidence class unless it comes through a trusted internal path.
- Pass-3 type-based admission bypass: covered. Agent-inferred decisions, warnings, errors, corrections, and rejected approaches stay RAW/Inbox.
- Duplicate RAW-to-ACTIVE FTS drift: covered. Duplicate reinforcement syncs FTS after status changes.
- Cross-process sleep/supersession semantics: covered for local SQLite by runtime lock rows with TTL.
- Graph link inference write-path contention: covered. Observe/work writes schedule bounded link inference as a post-commit background task, and recall drains completed link jobs before packet assembly while continuing safely if background link inference is still pending under load.
- Setup arbitrary target writes: covered. Trusted setup validates `target_dir` against configured workspace/config roots.
- Lesson provenance contamination: covered. Recent lesson updates require strong content overlap, content-plus-artifact agreement, or both file and test artifacts before merging sources.
- Pass-5 decoy/lesson metric cleanup: covered. Eval decoys use explicit eval labels and relevance predicates instead of lesson-token overlap.
- Loose decision extraction: covered defensively. Casual "decided" phrasing is not classified as an engineering decision unless it includes a real engineering decision signal.
- Per-supersession audit: covered. Supersession writes a single event-level mutation row with source event, cap, and affected memory IDs.
- Single schema source: covered. CLI argparse and MCP tool schemas are generated from the shared Pydantic-backed command registry.
- CLI split-brain: covered. CLI defaults to `ENGRAM_DB_PATH`.
- Replay UX and determinism: covered. TTY stdin fails fast, missing files exit non-zero, and replay round trips preserve event sequence.
- Inspector triage: covered. The inspector can approve, reject, and archive pending inbox items.
- Release proof: covered. `engram release check` runs strict doctor, 10k benchmark, Python wheel smoke, npm smoke, TypeScript build, MCP initialize, and integrity checks.
- Learning core: covered. Recall-time decay, outcome-weighted memory and Lesson Card utility, project onboarding packets, per-file fragility reports, and Lesson Card export/import are implemented and tested.
- Benchmark adapters: covered. Compare supports optional Mem0 and a generic subprocess adapter, with release-gated protocol validation and Engram-owned scoring.
- Provider token usage gaps: covered. `context_stats` reports packet size and provider-profile token estimates for Claude, Codex, Cline, OpenCode, OpenAI, and generic callers; savings percentages are only populated when an observed or supplied baseline exists.
- Release artifact hygiene: covered. The release gate rejects wheel, sdist, and npm tarball members that include local runtime databases, vector stores, caches, env files, keys, or ContextRelay/Engram state.

## Preserved Strengths

- Lesson Cards remain first-class schema, not documentation-only behavior.
- Evidence labels, lifecycle states, Memory Inbox, mutation audit, replay export, and local evals remain intact.
- Engram still stores engineering experience only: failures, decisions, lessons, corrections, files, commands, symbols, and tests as metadata tags.
- Engram still does not index source code or store raw chat transcripts as the product primitive.

## Intentionally Not Claimed

- Hosted/team SaaS readiness is not claimed in v0.10; team mode only adds guardrails.
- Million-memory scale is not claimed.
- Generic memory SDK parity is not claimed.
- Trademark safety for the Engram name is unresolved by code. The package identity is intentionally scoped as `@proofofwork/engram` and lowercase package names, but legal/name clearance remains external.

## Release Gate

Before npm release, run:

```bash
uv run pytest -q
npm --prefix packages/ts-client run build
uv run python -m compileall -q server tests scripts
uv run python scripts/live_score.py
uv run engram integrity verify
uv run python scripts/release_gate.py
uv build
cd packages/cli && npm pack --dry-run
```

For npm install proof, install the packed tarball into a temporary prefix and verify:

```bash
engram --version
engram integrity verify
engram-mcp --version
```
