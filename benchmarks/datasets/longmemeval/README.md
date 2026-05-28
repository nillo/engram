# LongMemEval Adapter Data

Do not vendor the full LongMemEval dataset in this repository.

Download it from the official project and pass the local path to Engram:

```bash
engram bench longmemeval --data /path/to/longmemeval_s.jsonl --output /tmp/engram-longmemeval
```

The adapter expects JSON or JSONL records with:

- `question` or `query`
- `haystack_sessions`, `sessions`, or `haystack`
- `answer_session_ids`
- `has_answer`
- optional `question_type`

The committed tiny fixture at `benchmarks/datasets/smoke/longmemeval_tiny.jsonl`
exists only to test the adapter shape.
