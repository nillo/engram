# Engram Benchmarks

Engram has three proof levels. They answer different questions and should not be
mixed in public claims.

Engram is beta software. Benchmark adapters are intended to make claims
reproducible, not to imply broad superiority over general memory platforms.

## 1. Release Smoke

```bash
uv run python scripts/live_score.py
```

This verifies the local product loop: Lesson Card creation, packet recall,
rejected-approach recall, Memory Inbox quarantine, replay, eval metrics, and
integrity. It is a release smoke test, not an industry benchmark.

## 2. Anti-Repeat Benchmark

```bash
uv run engram bench anti-repeat \
  --dataset benchmarks/datasets/smoke/anti_repeat.jsonl \
  --output /tmp/engram-anti-repeat
```

This is Engram's native benchmark. Each scenario creates a first work session
with a failure, rejected approach, proof test, and final fix. The second prompt
then checks whether Engram recalls the lesson before the agent repeats the
mistake.

Primary metrics:

- `lesson_recall_rate`
- `anti_repeat_rate`
- `proof_test_recall_rate`
- `rejected_approach_recall_rate`
- `source_tag_recall_rate`
- `context_savings_vs_full_history`
- `engram_anti_repeat_score`
- per-case `packet_tokens`, `raw_history_tokens`, `token_estimation_source`,
  and `savings_confidence`

Current smoke dataset result for v0.10: `engram_anti_repeat_score=1.0`,
`lesson_recall_rate=1.0`, `proof_test_recall_rate=1.0`, and
`rejected_approach_recall_rate=1.0`.

The weighted score is:

```text
30% lesson recall
25% forbidden/wrong-path suppression
15% proof-test recall
10% rejected-approach recall
10% expected phrase recall
10% source tag recall
```

## 3. LongMemEval-Style Retrieval

```bash
uv run engram bench longmemeval \
  --data benchmarks/datasets/smoke/longmemeval_tiny.jsonl \
  --output /tmp/engram-longmemeval
```

This adapter lets Engram report memory-retrieval metrics that can be compared
with broader persistent-memory systems. The tiny committed fixture only proves
the adapter shape. For a real number, download the official LongMemEval data and
pass the local file path.

Reported metrics:

- `recall_at_1`
- `recall_at_5`
- `recall_at_10`
- `mrr`
- `precision_at_k`
- `abstention_accuracy`
- `knowledge_update_accuracy`
- `context_savings_vs_full_history`
- `latency_p50_ms`
- `latency_p95_ms`

Current tiny-fixture result for v0.10: `recall_at_5=1.0`, `mrr=0.75`,
`abstention_accuracy=1.0`, and `knowledge_update_accuracy=1.0`.

Engram currently reports retrieval quality only. It does not claim answer
generation accuracy unless a separate reader/evaluator model is added.

## Context Efficiency Metrics

Engram measures what it controls and estimates what providers do not expose.
Claude Code, Codex, Cline, OpenCode, and generic MCP clients do not need to
return token usage for Engram to report packet size.

Every recall/prepare response can include `context_stats`:

- exact packet characters and bytes
- estimated packet tokens using the selected provider profile
- selected memory count and dropped candidate count
- savings percentage only when a real baseline is available
- confidence labels: `measured`, `estimated`, or `unavailable`

Benchmarks always have a baseline because the fixture contains the prior
history. Runtime calls only show percentage savings when one of these is
provided:

- `baseline_tokens`
- `baseline_text`
- hook-captured or replayed session history

Do not claim savings from hidden model/coder precontext. If Engram has no
observed baseline, the correct result is `savings_confidence=unavailable`.

## Compare Wrapper

```bash
uv run engram bench compare \
  --system all \
  --dataset benchmarks/datasets/smoke/anti_repeat.jsonl
```

The compare command is fully runnable locally. Supported systems:

- `engram`: the real Engram write/manage/read loop.
- `full-history`: a raw full-history baseline that sends the prior session back.
- `no-memory`: a baseline that sends only the next prompt.
- `mem0`: optional Mem0 Python adapter.
- `external`: generic subprocess adapter for competitor scripts.
- `all`: runs all three and reports deltas.

Use this first when testing a benchmark dataset. It should show whether Engram
beats no-memory and whether it beats raw history on proof-governed structure
rather than just phrase recall.

External competitors should be added through the same adapter shape before
publishing competitor numbers.

## Benchmark Adapter Layer

Adapters are benchmark-only. They do not affect Engram's runtime recall path and
they do not index source code.

Mem0 example:

```bash
uv run engram bench compare \
  --system engram,mem0 \
  --dataset benchmarks/datasets/smoke/anti_repeat.jsonl
```

The Mem0 adapter imports the optional `mem0` package only when `--system mem0`
is selected. Install the adapter dependencies with:

```bash
uv sync --extra adapters
```

If `MEM0_API_KEY` is present, Engram uses `MemoryClient`; otherwise it tries
local `Memory` / `Memory.from_config(...)`. Pass adapter config as JSON:

```bash
uv run engram bench compare \
  --system mem0 \
  --adapter-config '{"user_id":"engram-local-bench"}' \
  --dataset benchmarks/datasets/smoke/anti_repeat.jsonl
```

Current checked-in Mem0 smoke result:

- path: `benchmarks/results/mem0-smoke-local/results.json`
- setup: real `mem0ai` package, local FastEmbed, local Qdrant, no API key,
  `infer=False` raw memory writes
- Engram score: `engram.engram_anti_repeat_score=1.0`
- Mem0 score: `mem0.engram_anti_repeat_score=0.9`
- Main gap on this dataset: Engram recalls rejected approaches
  (`engram.rejected_approach_recall_rate=1.0`), local raw Mem0 does not
  (`mem0.rejected_approach_recall_rate=0.0`)

This supports only the narrow anti-repeat smoke claim. It does not claim Engram
beats hosted Mem0, Mem0 with LLM extraction, or Mem0 on general user-memory
benchmarks.

Generic subprocess example:

```bash
uv run engram bench compare \
  --system engram,external \
  --adapter-name reporecall \
  --adapter-command "uv run python adapters/reporecall_adapter.py" \
  --dataset benchmarks/datasets/smoke/anti_repeat.jsonl
```

Subprocess adapter input on stdin:

```json
{
  "schema_version": 1,
  "benchmark": "anti-repeat",
  "cases": [],
  "budget_tokens": 1400,
  "adapter_config": {}
}
```

Subprocess adapter output on stdout:

```json
{
  "schema_version": 1,
  "system": "reporecall",
  "case_packets": [
    {
      "scenario_id": "sql-alias-recall",
      "packet": "text the target system would send to the model",
      "selected_memory_ids": [],
      "details": {}
    }
  ]
}
```

Engram scores external packets itself. Adapter-provided scores are ignored so
competitors cannot self-score. Invalid JSON, nonzero exit, timeouts, duplicate
scenario IDs, or missing case packets fail the benchmark.

## Market-Proof Plan

The current benchmark suite is enough to prove Engram against local baselines,
but not enough to claim it beats Mem0, Zep, AgentMemory, or another external
memory system. Keep the public story honest.

External context:

- Mem0 publishes general memory benchmark claims and reports more than 90%
  token-cost savings versus full-context methods in its paper:
  <https://arxiv.org/abs/2504.19413>.
- Zep/Graphiti publishes temporal-knowledge-graph memory claims:
  <https://arxiv.org/abs/2501.13956> and
  <https://github.com/getzep/graphiti>.
- Letta Code documents a memory-first coding-agent runtime with durable memory,
  self-editing, MemFS, and sleep-time reflection:
  <https://docs.letta.com/letta-code/memory>.
- AgentMemory is a direct persistent-memory-for-coding-agents competitor with
  hook/MCP positioning and public benchmark claims:
  <https://github.com/rohitg00/agentmemory>.

What can be used now:

- The anti-repeat benchmark as Engram's first native proof: failure, rejected
  approach, proof test, fix, and second-session recall.
- `engram bench compare --system all` as a local A/B/C comparison against
  `full-history` and `no-memory`.
- `engram bench compare --system engram,mem0` as the first named external
  adapter path. The checked-in local Mem0 smoke result is narrow but real:
  Engram `1.0`, local raw Mem0 `0.9`.
- `engram bench compare --system engram,external --adapter-command ...` for
  products such as Zep, AgentMemory, RepoRecall, or custom baselines.
- Reproducible report metadata: dataset hash, Engram version, git commit, and
  per-case details.
- The smoke anti-repeat scenarios as a 60-90 second demo script: show a vanilla
  agent repeating a known failure, then show an Engram-equipped agent recalling
  the Lesson Card and avoiding it.
- The no-code-indexing boundary: Engram measures experience memory, not code
  search quality.

What should not be claimed yet:

- "Better than Mem0/Zep/AgentMemory" as a broad claim. The checked-in Mem0
  result only covers local raw Mem0 on Engram's anti-repeat smoke dataset.
- Semantic recall superiority while the default embedder is still the local hash
  sketch. Semantic mode can be benchmarked, but it must be named explicitly.
- Hosted, team, or cross-repo network effects until those product surfaces exist.
- A learned neural controller. Engram has deterministic decay and outcome-weighted
  utility, but it does not train the LLM or learn new model weights.
- A general-purpose memory-platform win. Engram's wedge is anti-repeat
  engineering memory for coding agents.

Next proof gates:

1. Add one real external adapter first, preferably the closest local competitor
   that can run repeatably in CI or a documented local script.
2. Add a semantic-mode benchmark command that installs or verifies the optional
   semantic embedder path and reports the embedder in the result metadata.
3. Publish one demo report and one short video using the same checked-in dataset
   so the wedge is visible before any broader marketing claim.

## Report Files

When `--output` is provided, each benchmark writes:

- `results.json`: machine-readable metrics and per-case details
- `report.md`: human-readable summary

Every public benchmark claim should cite the dataset path, Engram version, git
commit, and the generated `results.json`.

`results.json` includes `dataset_hash`, `engram_version`, and `git_commit` so a
published score can be reproduced against the exact dataset and revision.
