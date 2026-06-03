from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import json
import re
import tarfile
import tomllib
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_ARTIFACT_PARTS = {
    ".contextrelay",
    ".engram",
    ".mem",
    "__pycache__",
    ".pytest_cache",
    ".venv",
    "node_modules",
    "qdrant",
}
FORBIDDEN_ARTIFACT_SUFFIXES = {
    ".db",
    ".sqlite",
    ".sqlite3",
    ".sqlite3-shm",
    ".sqlite3-wal",
    ".pem",
    ".key",
    ".p8",
    ".p12",
    ".crt",
    ".cer",
}
FORBIDDEN_ARTIFACT_NAMES = {
    ".env",
    "history.db",
    "token",
    "proxy-token",
    "viewer-token",
}


def run(command: list[str], cwd: Path = ROOT) -> None:
    print(f"$ {' '.join(command)}", flush=True)
    completed = subprocess.run(command, cwd=cwd, text=True)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)


def run_json(command: list[str], cwd: Path = ROOT) -> dict:
    print(f"$ {' '.join(command)}", flush=True)
    completed = subprocess.run(command, cwd=cwd, text=True, capture_output=True)
    if completed.stdout:
        print(completed.stdout, end="")
    if completed.stderr:
        print(completed.stderr, end="", file=sys.stderr)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)
    return json.loads(completed.stdout)


def require_metric(metrics: dict, name: str, minimum: float) -> None:
    value = float(metrics.get(name, -1))
    if value < minimum:
        raise RuntimeError(f"benchmark regression: {name}={value} < {minimum}")


def _artifact_members(path: Path) -> list[str]:
    if path.suffix == ".whl" or path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            return archive.namelist()
    if path.suffixes[-2:] == [".tar", ".gz"] or path.suffix == ".tgz":
        with tarfile.open(path) as archive:
            return archive.getnames()
    raise RuntimeError(f"unsupported artifact for content check: {path}")


def assert_artifact_clean(path: Path) -> None:
    bad: list[str] = []
    for name in _artifact_members(path):
        parts = set(Path(name).parts)
        leaf = Path(name).name
        if parts & FORBIDDEN_ARTIFACT_PARTS:
            bad.append(name)
            continue
        if leaf in FORBIDDEN_ARTIFACT_NAMES or leaf.startswith(".env."):
            bad.append(name)
            continue
        if any(leaf.endswith(suffix) for suffix in FORBIDDEN_ARTIFACT_SUFFIXES):
            bad.append(name)
    if bad:
        preview = ", ".join(sorted(bad)[:8])
        raise RuntimeError(f"artifact {path.name} contains forbidden production files: {preview}")


def assert_versions_aligned() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    versions = {
        "pyproject.toml": pyproject["project"]["version"],
        "packages/cli/package.json": json.loads((ROOT / "packages/cli/package.json").read_text(encoding="utf-8"))["version"],
        "packages/ts-client/package.json": json.loads((ROOT / "packages/ts-client/package.json").read_text(encoding="utf-8"))["version"],
    }
    match = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "server/engram/version.py").read_text(encoding="utf-8"))
    if match:
        versions["server/engram/version.py"] = match.group(1)
    distinct = set(versions.values())
    if len(distinct) != 1:
        detail = ", ".join(f"{name}={value}" for name, value in sorted(versions.items()))
        raise RuntimeError(f"version drift across release sources: {detail}")
    print(f"version aligned: {distinct.pop()}", flush=True)


def main() -> int:
    assert_versions_aligned()
    run(["uv", "run", "pytest", "-q"])
    run(["uv", "run", "python", "-m", "compileall", "-q", "server", "tests", "scripts"])
    run(["uv", "run", "python", "scripts/live_score.py"])
    run(["uv", "run", "engram", "integrity", "verify"])
    run(["uv", "run", "engram", "doctor", "--strict"])
    if shutil.which("gitleaks"):
        run(["gitleaks", "detect", "--no-git", "--redact", "--source", "."])
    else:
        print("gitleaks not found; skipping optional secret scan", flush=True)
    run(["uv", "run", "engram", "benchmark", "run", "--size", "10000"])
    run([
        "uv",
        "run",
        "python",
        "scripts/stress_gate.py",
        "--size",
        "100000",
        "--drift-cycles",
        "30",
        "--hook-workers",
        "8",
        "--hook-sessions",
        "64",
        "--sleep-cycles",
        "25",
        "--max-think-seconds",
        "5",
    ])
    anti_repeat = run_json(["uv", "run", "engram", "bench", "anti-repeat", "--dataset", "benchmarks/datasets/smoke/anti_repeat.jsonl"])
    require_metric(anti_repeat["metrics"], "engram_anti_repeat_score", 1.0)
    require_metric(anti_repeat["metrics"], "lesson_recall_rate", 1.0)
    require_metric(anti_repeat["metrics"], "proof_test_recall_rate", 1.0)
    require_metric(anti_repeat["metrics"], "rejected_approach_recall_rate", 1.0)
    longmem = run_json(["uv", "run", "engram", "bench", "longmemeval", "--data", "benchmarks/datasets/smoke/longmemeval_tiny.jsonl"])
    require_metric(longmem["metrics"], "recall_at_5", 1.0)
    require_metric(longmem["metrics"], "mrr", 0.75)
    require_metric(longmem["metrics"], "abstention_accuracy", 1.0)
    require_metric(longmem["metrics"], "knowledge_update_accuracy", 1.0)
    compare = run_json(["uv", "run", "engram", "bench", "compare", "--system", "all", "--dataset", "benchmarks/datasets/smoke/anti_repeat.jsonl"])
    require_metric(compare["metrics"], "engram.engram_anti_repeat_score", compare["metrics"]["full-history.engram_anti_repeat_score"])
    require_metric(compare["metrics"], "engram.engram_anti_repeat_score", compare["metrics"]["no-memory.engram_anti_repeat_score"])
    require_metric(compare["metrics"], "engram_vs_full_history_delta", 0.4)
    require_metric(compare["metrics"], "engram_vs_no_memory_delta", 0.75)
    external = run_json([
        "uv",
        "run",
        "engram",
        "bench",
        "compare",
        "--system",
        "engram,external",
        "--adapter-name",
        "fixture",
        "--adapter-command",
        f"{sys.executable} tests/fixtures/anti_repeat_external_adapter.py",
        "--dataset",
        "benchmarks/datasets/smoke/anti_repeat.jsonl",
    ])
    require_metric(external["metrics"], "engram.engram_anti_repeat_score", 1.0)
    require_metric(external["metrics"], "fixture.expected_phrase_recall_rate", 1.0)
    run(["npm", "--prefix", "packages/ts-client", "run", "build"])
    dist = ROOT / "dist"
    if dist.exists():
        shutil.rmtree(dist)
    run(["uv", "build"])
    for artifact in sorted((ROOT / "dist").glob("engram-*")):
        assert_artifact_clean(artifact)

    with tempfile.TemporaryDirectory(prefix="engram-release-gate-") as temp_raw:
        temp = Path(temp_raw)
        venv = temp / "venv"
        run([sys.executable, "-m", "venv", str(venv)])
        wheels = sorted((ROOT / "dist").glob("engram-*.whl"))
        if not wheels:
            raise RuntimeError("uv build did not produce a wheel")
        pip = venv / "bin" / "pip"
        engram = venv / "bin" / "engram"
        run([str(pip), "install", str(wheels[-1])])
        run([str(engram), "--version"])
        run([str(engram), "doctor", "--strict"])

        run(["npm", "pack", "--pack-destination", str(temp)], ROOT / "packages/cli")
        tarballs = sorted(temp.glob("proofofwork-engram-*.tgz")) or sorted(temp.glob("engram-*.tgz"))
        if not tarballs:
            raise RuntimeError("npm pack did not produce an @proofofwork/engram tarball")
        assert_artifact_clean(tarballs[-1])
        prefix = temp / "prefix"
        run(["npm", "install", "-g", "--prefix", str(prefix), str(tarballs[-1])])
        bin_dir = prefix / "bin"
        run([str(bin_dir / "engram"), "--version"])
        run([str(bin_dir / "engram"), "integrity", "verify"])
        initialize = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
        mcp = subprocess.run(
            [str(bin_dir / "engram-mcp")],
            input=initialize,
            text=True,
            capture_output=True,
            check=False,
        )
        if mcp.returncode != 0:
            sys.stderr.write(mcp.stderr)
            sys.stderr.write(mcp.stdout)
            return mcp.returncode
        if '"name": "engram"' not in mcp.stdout and '"name":"engram"' not in mcp.stdout:
            sys.stderr.write(mcp.stdout)
            raise RuntimeError("MCP initialize did not return Engram server info")

    if not shutil.which("uv"):
        raise RuntimeError("uv disappeared during release gate")
    print("release gate passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
