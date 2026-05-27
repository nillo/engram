# Engram Release

Engram v0.8 targets a hardened local npm/Python release for single-user coding
agents, with team-mode guardrails but no hosted SaaS claim.

NPM package names:

- CLI/runtime wrapper: `@proofofwork/engram`
- TypeScript client: `@proofofwork/engram-client`

Run the full release gate:

```bash
uv run python scripts/release_gate.py
# or
uv run engram release check
```

Latest local verification: `uv run pytest -q` reported `72 passed`,
`scripts/live_score.py` reported `score: 100 / 124`, and the release gate
passed.

```mermaid
flowchart LR
  Tests[pytest + compileall] --> Score[live_score smoke eval]
  Score --> Integrity[doctor + integrity verify]
  Integrity --> Build[Python wheel + TS build]
  Build --> NPM[npm pack + temp global install]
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
npm install -g --prefix "$tmp" proofofwork-engram-0.8.0.tgz
"$tmp/bin/engram" --version
"$tmp/bin/engram" integrity verify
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

v0.8 release checks include:

- `engram doctor --strict`
- `engram benchmark run --size 10000`
- ID-based eval metrics for lessons, decoys, stale memories, and token savings
- FTS, mutation, inbox, orphan-link, and embedding-drift integrity checks
- replay determinism and hook-to-runtime integration coverage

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

`/v1/setup` writes files only when `ENGRAM_TRUSTED_SETUP=1`; prefer the local CLI
for setup writes. Non-dry-run setup also validates `target_dir` against the
workspace/config allow-list. Team mode requires `ENGRAM_API_TOKEN` and explicit
`ENGRAM_DB_PATH`.

## Inspector

Open `inspector/index.html` against the local server. If `ENGRAM_API_TOKEN` is set,
enter the token in the inspector token field. If loading from a browser origin,
set `ENGRAM_CORS_ORIGINS` to that origin.
