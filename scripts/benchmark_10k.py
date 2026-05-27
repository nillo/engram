from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from engram.models import BenchmarkRunRequest
from engram.service import MemoryRuntime


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=10_000)
    parser.add_argument("--scope", default="bench")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        mem = MemoryRuntime(Path(tmp) / "bench.sqlite3")
        report = mem.run_benchmark(BenchmarkRunRequest(scope=args.scope, size=args.count))
        print(json.dumps(report.model_dump(mode="json"), sort_keys=True))


if __name__ == "__main__":
    main()
