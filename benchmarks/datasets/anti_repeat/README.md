# Engram Anti-Repeat Benchmark Dataset

Place JSONL scenario files here when running larger local benchmarks.

Each line is one scenario with:

- `scenario_id`
- `session_1_goal`
- `session_1_events`
- `session_1_outcome`
- `session_2_prompt`
- `expected_recalled_phrases`
- `forbidden_recalled_phrases`
- `expected_files`
- `expected_tests`

The committed smoke dataset lives in `benchmarks/datasets/smoke/anti_repeat.jsonl`
and is intentionally small enough for CI.
