from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def run(command: list[str], cwd: Path = ROOT) -> None:
    print(f"$ {' '.join(command)}", flush=True)
    completed = subprocess.run(command, cwd=cwd, text=True)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)


def main() -> int:
    run(["uv", "run", "pytest", "-q"])
    run(["uv", "run", "python", "-m", "compileall", "-q", "server", "tests", "scripts"])
    run(["uv", "run", "python", "scripts/live_score.py"])
    run(["uv", "run", "engram", "integrity", "verify"])
    run(["uv", "run", "engram", "doctor", "--strict"])
    run(["uv", "run", "engram", "benchmark", "run", "--size", "10000"])
    run(["npm", "--prefix", "packages/ts-client", "run", "build"])
    dist = ROOT / "dist"
    if dist.exists():
        shutil.rmtree(dist)
    run(["uv", "build"])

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
