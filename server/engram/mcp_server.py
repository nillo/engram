from __future__ import annotations

import json
import os
import sys
from typing import Any

from .branding import DEFAULT_DB_PATH, MCP_SERVER_NAME
from .project import project_context
from .service import MemoryRuntime
from .tool_registry import call_mcp_tool, mcp_tools, render_cli_result
from .version import __version__


TOOLS: list[dict[str, Any]] = mcp_tools()


class McpServer:
    def __init__(self) -> None:
        self.runtime = MemoryRuntime(os.getenv("ENGRAM_DB_PATH", DEFAULT_DB_PATH))
        self.default_scope = project_context().scope

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        if method == "notifications/initialized":
            return None
        if method == "initialize":
            return self._result(
                message,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": MCP_SERVER_NAME, "version": __version__},
                },
            )
        if method == "tools/list":
            return self._result(message, {"tools": TOOLS})
        if method == "tools/call":
            return self._result(message, self._call_tool(message.get("params", {})))
        return self._error(message, -32601, f"unknown method: {method}")

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        result = call_mcp_tool(self.runtime, name, args, self.default_scope)
        return {"content": [{"type": "text", "text": render_cli_result(result)}]}

    def _result(self, message: dict[str, Any], result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message.get("id"), "result": result}

    def _error(self, message: dict[str, Any], code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": code, "message": text}}


def main() -> None:
    if "--version" in sys.argv[1:] or "-V" in sys.argv[1:]:
        print(f"engram-mcp {__version__}")
        return
    server = McpServer()
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            response = server.handle(json.loads(line))
        except Exception as exc:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": str(exc)}}
        if response is not None:
            print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
