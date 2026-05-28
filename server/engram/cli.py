from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .branding import DEFAULT_DB_PATH
from .project import project_context
from .service import MemoryRuntime
from .tool_registry import build_cli_parser, render_cli_result, run_cli_handler
from .version import __version__


def main() -> None:
    prog = Path(sys.argv[0]).name or "engram"
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--db", default=os.getenv("ENGRAM_DB_PATH", DEFAULT_DB_PATH))
    default_scope = project_context().scope
    build_cli_parser(parser, default_scope)
    parser.set_defaults(version=__version__)
    args = parser.parse_args()
    runtime = MemoryRuntime(args.db)
    try:
        result, code = run_cli_handler(
            runtime,
            args,
            default_scope,
            Path(__file__).resolve().parents[2] / "scripts" / "release_gate.py",
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    except OSError as exc:
        label = "replay file error" if getattr(args, "_engram_handler", "") == "replay_run" else "file error"
        print(f"{label}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if result is not None:
        print(render_cli_result(result, getattr(args, "output_format", "json")))
    if code:
        raise SystemExit(code)


if __name__ == "__main__":
    main()
