# Engram Release

Engram v0.10 targets a hardened local npm/Python release for single-user coding
agents, with adaptive recall, provider-independent context metering,
onboarding/fragility surfaces, lesson packs, and team-mode guardrails but no
hosted SaaS claim.

Status: beta / work in progress. v0.10 is release-gated for local-first
single-user use, but the public API, package layout, and benchmark adapters are
still pre-1.0.

NPM package names:

- CLI/runtime wrapper: `@proofofwork/engram`
- TypeScript client: `@proofofwork/engram-client`

Run the full release gate:

```bash
uv run python scripts/release_gate.py
# or
uv run engram release check
```

Latest local verification: `uv run pytest -q` reported `92 passed`,
`scripts/live_score.py` reported `score: 100 / 124`, anti-repeat benchmark
reported score `1.0`, LongMemEval-style retrieval reported `recall_at_5=1.0`,
and the release gate passed.

```mermaid
flowchart LR
  Tests[pytest + compileall] --> Score[live_score smoke eval]
  Score --> Bench[anti-repeat + LongMemEval + compare]
  Bench --> Meter[context stats confidence checks]
  Meter --> Integrity[doctor + integrity verify]
  Integrity --> Secrets[gitleaks secret scan]
  Secrets --> Build[Python wheel + TS build]
  Build --> Contents[artifact content check]
  Contents --> NPM[npm pack + temp global install]
  NPM --> MCP[MCP initialize smoke]
  MCP --> Gate[release gate passed]
```

## NPM Release Path

Build and verify the npm package:

```bash
cd packages/cli
npm pack --dry-run
npm pack
```

The package uses `packages/cli/scripts/sync-runtime.mjs` during `prepack` to
bundle the Python runtime into `.engram-runtime`. The Node binaries resolve in
this order:

1. `ENGRAM_REPO_ROOT`
2. bundled `.engram-runtime`
3. installed Python scripts

Smoke a packed tarball before publishing:

```bash
tmp=$(mktemp -d)
npm install -g --prefix "$tmp" proofofwork-engram-0.10.1.tgz
"$tmp/bin/engram" --version
"$tmp/bin/engram" integrity verify
gitleaks detect --no-git --redact --source .
printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n' \
  | "$tmp/bin/engram-mcp"
rm -rf "$tmp"
```

## Python Release Path

Build Python artifacts:

```bash
uv build
```

The project exposes Engram script names:

- `engram`, `engram-mcp`, `engram-hook`

Publish only after the same test gate used for npm passes.

The release gate also builds a wheel, installs it into a temporary virtualenv,
and verifies `engram --version` plus `engram doctor --strict`.

## Integrity Gates

v0.10 release checks include:

- `engram doctor --strict`
- `engram benchmark run --size 10000`
- `python scripts/stress_gate.py --size 100000 --drift-cycles 30 --hook-workers 8 --hook-sessions 64 --sleep-cycles 25`
- `engram bench anti-repeat --dataset benchmarks/datasets/smoke/anti_repeat.jsonl`
- `engram bench longmemeval --data benchmarks/datasets/smoke/longmemeval_tiny.jsonl`
- `engram bench compare --system all --dataset benchmarks/datasets/smoke/anti_repeat.jsonl`
- `engram bench compare --system engram,external --adapter-command <fixture>`
- ID-based eval metrics for lessons, decoys, stale memories, and token savings
- provider-independent `context_stats` for packet size, estimation source, and
  baseline-aware savings confidence
- FTS, mutation, inbox, orphan-link, and embedding-drift integrity checks
- production stress coverage for 100k resident memories, long-running
  lifecycle drift, concurrent hook writes, repeated sleep/consolidation, and
  final global integrity
- local secret scanning with `gitleaks detect --no-git --redact --source .`
  when `gitleaks` is installed
- wheel, sdist, and npm tarball content checks reject local databases, caches,
  vector stores, env files, keys, and ContextRelay/Engram runtime state
- replay determinism and hook-to-runtime integration coverage
- recall-time decay and outcome-weighted lesson utility tests
- onboarding packets, fragility reports, and lesson pack import/export tests

## Embeddings

Default releases use deterministic hash embeddings. Semantic embeddings are
optional:

```bash
uv sync --extra semantic
ENGRAM_EMBEDDER=semantic uv run engram embeddings rebuild
uv run engram integrity verify
```

`engram integrity verify` reports embedding drift when stored vectors were built
with a different provider, model, or dimension count than the active embedder.

## Local Server Hardening

Recommended local server command:

```bash
ENGRAM_API_TOKEN="$(openssl rand -hex 16)" \
ENGRAM_CORS_ORIGINS="http://localhost:5173" \
uv run uvicorn engram.app:app --app-dir server --host 127.0.0.1 --port 8000
```

`/health` is an unauthenticated liveness check. `/ready` is a readiness check
that returns version, database path, integrity status, and warnings; if
`ENGRAM_API_TOKEN` is set, `/ready` requires the same bearer token as the rest
of the API.

`/v1/setup` writes files only when `ENGRAM_TRUSTED_SETUP=1`; prefer the local CLI
for setup writes. Non-dry-run setup also validates `target_dir` against the
workspace/config allow-list. Team mode requires `ENGRAM_API_TOKEN` and explicit
`ENGRAM_DB_PATH`.

## Inspector

Open `inspector/index.html` against the local server. If `ENGRAM_API_TOKEN` is set,
enter the token in the inspector token field. If loading from a browser origin,
set `ENGRAM_CORS_ORIGINS` to that origin.
