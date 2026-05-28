# Engram Benchmark Adapters

Benchmark adapters let Engram compare memory systems on the same anti-repeat
dataset. They are not runtime integrations and they must not change Engram's
recall behavior.

```mermaid
sequenceDiagram
  participant CLI as engram bench compare
  participant Registry as Adapter Registry
  participant Adapter as Mem0 / Subprocess
  participant Scorer as Engram Evaluator
  participant Report as results.json / report.md

  CLI->>Registry: system list + dataset
  Registry->>Adapter: seed first session + second prompt
  Adapter-->>Registry: packet per scenario
  Registry->>Scorer: normalized packets
  Scorer-->>Report: metrics + case details
```

## Built-In Systems

- `engram`: real Engram write/manage/read loop.
- `full-history`: raw first-session history baseline.
- `no-memory`: second prompt only.
- `mem0`: optional Mem0 Python adapter.
- `external`: subprocess adapter protocol for any competitor script.

## Subprocess Protocol

Engram sends JSON to stdin:

```json
{
  "schema_version": 1,
  "benchmark": "anti-repeat",
  "cases": [],
  "budget_tokens": 1400,
  "adapter_config": {}
}
```

The adapter returns JSON on stdout:

```json
{
  "schema_version": 1,
  "system": "my-system",
  "case_packets": [
    {
      "scenario_id": "scenario-id",
      "packet": "memory context the target system would provide",
      "selected_memory_ids": [],
      "details": {}
    }
  ]
}
```

`scenario_id` values must match the input dataset exactly. Engram ignores
adapter-provided scores and computes all metrics with its own evaluator.

## Commands

```bash
uv run engram bench compare \
  --system engram,external \
  --adapter-name my-system \
  --adapter-command "uv run python adapters/my_system.py" \
  --adapter-config '{"mode":"local"}' \
  --dataset benchmarks/datasets/smoke/anti_repeat.jsonl \
  --output /tmp/engram-my-system
```

Use `--adapter-timeout` to raise the subprocess timeout for slower systems.

## Mem0

```bash
uv run engram bench compare \
  --system engram,mem0 \
  --dataset benchmarks/datasets/smoke/anti_repeat.jsonl
```

The adapter imports Mem0 only when selected. If `MEM0_API_KEY` is set, Engram
uses the hosted `MemoryClient`; otherwise it tries local `Memory` construction
and `Memory.from_config(...)` when adapter config is provided.

## Claim Policy

Attach the generated `results.json` when making external claims. A passing local
release gate proves Engram's benchmark plumbing, not superiority over a named
competitor. Named superiority requires the same dataset, the adapter command,
the dataset hash, the Engram version, and the generated result file.
