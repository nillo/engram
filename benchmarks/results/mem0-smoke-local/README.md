# Mem0 Smoke Comparison

Generated with Engram v0.10 on the committed anti-repeat smoke dataset.

This run uses the real `mem0ai` package with local FastEmbed embeddings and a
local Qdrant store. It does not use an OpenAI or Mem0 API key. The adapter stores
raw memories with Mem0's `infer=False` path because no LLM credential is
available in this environment.

Command shape:

```bash
CONFIG='{"llm":{"provider":"lmstudio","config":{"model":"local-unused"}},"embedder":{"provider":"fastembed","config":{"model":"sentence-transformers/all-MiniLM-L6-v2","embedding_dims":384}},"vector_store":{"provider":"qdrant","config":{"collection_name":"engram_mem0_smoke_v010","path":"benchmarks/results/mem0-smoke-local/qdrant-v010","embedding_model_dims":384}},"history_db_path":"benchmarks/results/mem0-smoke-local/history-v010.db"}'

uv run engram bench compare \
  --system engram,mem0 \
  --dataset benchmarks/datasets/smoke/anti_repeat.jsonl \
  --adapter-config "$CONFIG" \
  --output benchmarks/results/mem0-smoke-local
```

Result summary:

- Engram anti-repeat score: `1.0`
- Mem0 anti-repeat score: `0.9`
- Engram rejected-approach recall: `1.0`
- Mem0 rejected-approach recall: `0.0`

This result supports a narrow claim: Engram's Lesson Card schema preserves the
rejected-approach signal on this anti-repeat smoke dataset better than a raw
local Mem0 memory configuration. It is not a broad claim against hosted Mem0,
Mem0 with an LLM extraction policy, or unrelated memory benchmarks.
