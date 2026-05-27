from __future__ import annotations

import json
import os
import sys
from typing import Any

from .models import (
    EventKind,
    EvalRunRequest,
    MemoryIntent,
    MemoryReviewAction,
    MemoryReviewUpdateRequest,
    MemoryPolicyMode,
    ObservedEvent,
    SetupRequest,
    SleepRequest,
    ThinkRequest,
    WorkEventKind,
    WorkEventRequest,
    WorkFinishRequest,
    WorkPrepareRequest,
    WorkStartRequest,
)
from .service import MemoryRuntime


TOOLS: list[dict[str, Any]] = [
    {
        "name": "mem_observe",
        "description": "Observe raw user, assistant, tool, system, or outcome content through the memory admission gate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string"},
                "scope": {"type": "string", "default": "global"},
                "kind": {"type": "string", "enum": [kind.value for kind in EventKind], "default": "user"},
                "actor": {"type": "string", "default": "user"},
                "metadata": {"type": "object"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "mem_think",
        "description": "Recall a compact context packet for a goal without starting an engineering work session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string"},
                "scope": {"type": "string", "default": "global"},
                "budget_tokens": {"type": "integer", "default": 900},
                "task_state": {"type": "object"},
                "intent": {"type": "string", "enum": [intent.value for intent in MemoryIntent]},
            },
            "required": ["goal"],
        },
    },
    {
        "name": "mem_start",
        "description": "Start an engineering work session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string"},
                "scope": {"type": "string", "default": "global"},
                "agent": {"type": "string", "default": "mcp"},
            },
            "required": ["goal"],
        },
    },
    {
        "name": "mem_prepare",
        "description": "Prepare an engineering working-memory packet before coding-agent work.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string"},
                "scope": {"type": "string", "default": "global"},
                "files": {"type": "array", "items": {"type": "string"}},
                "symbols": {"type": "array", "items": {"type": "string"}},
                "budget_tokens": {"type": "integer", "default": 1200},
                "intent": {"type": "string", "enum": [intent.value for intent in MemoryIntent]},
            },
            "required": ["goal"],
        },
    },
    {
        "name": "mem_record",
        "description": "Record an engineering event: decision, failure, command, test, correction, or note.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "kind": {"type": "string", "enum": [kind.value for kind in WorkEventKind]},
                "content": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "symbols": {"type": "array", "items": {"type": "string"}},
                "commands": {"type": "array", "items": {"type": "string"}},
                "tests": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["session_id", "kind", "content"],
        },
    },
    {
        "name": "mem_finish",
        "description": "Finish an engineering work session and store the outcome.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "outcome": {"type": "string"},
                "success": {"type": "boolean", "default": True},
                "remaining_risk": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "tests": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["session_id", "outcome"],
        },
    },
    {
        "name": "mem_sleep",
        "description": "Consolidate memories and update the living engineering wiki.",
        "inputSchema": {
            "type": "object",
            "properties": {"scope": {"type": "string", "default": "global"}},
        },
    },
    {
        "name": "mem_inspect",
        "description": "Inspect one memory by id, including evidence and lifecycle fields.",
        "inputSchema": {
            "type": "object",
            "properties": {"memory_id": {"type": "string"}},
            "required": ["memory_id"],
        },
    },
    {
        "name": "mem_audit",
        "description": "Read memory mutation audit records.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string"},
                "memory_id": {"type": "string"},
            },
        },
    },
    {
        "name": "mem_trace",
        "description": "Read an activation trace.",
        "inputSchema": {
            "type": "object",
            "properties": {"trace_id": {"type": "string"}},
            "required": ["trace_id"],
        },
    },
    {
        "name": "mem_error_book",
        "description": "Read prior failures, warnings, rejected approaches, and user corrections.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "default": "global"},
                "mode": {"type": "string", "enum": ["flat", "structured"], "default": "flat"},
            },
        },
    },
    {
        "name": "mem_lessons",
        "description": "Read anti-repeat Lesson Cards for prior failures and fixes.",
        "inputSchema": {
            "type": "object",
            "properties": {"scope": {"type": "string", "default": "global"}},
        },
    },
    {
        "name": "mem_inbox",
        "description": "List or update pending memory review items.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "default": "global"},
                "review_id": {"type": "string"},
                "action": {"type": "string", "enum": [action.value for action in MemoryReviewAction]},
                "reason": {"type": "string"},
            },
        },
    },
    {
        "name": "mem_eval_summary",
        "description": "Run the local memory replay/eval summary for a scope.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "default": "global"},
                "name": {"type": "string", "default": "mcp"},
            },
        },
    },
    {
        "name": "mem_setup",
        "description": "Return setup commands and config files for agents.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "default": "all"},
                "dry_run": {"type": "boolean", "default": True},
                "policy_mode": {"type": "string", "enum": [mode.value for mode in MemoryPolicyMode], "default": "assist"},
            },
        },
    },
]


class McpServer:
    def __init__(self) -> None:
        self.runtime = MemoryRuntime(os.getenv("MEM_DB_PATH", ".mem/mem.sqlite3"))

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
                    "serverInfo": {"name": "mem", "version": "0.3.2"},
                },
            )
        if method == "tools/list":
            return self._result(message, {"tools": TOOLS})
        if method == "tools/call":
            return self._result(message, self._call_tool(message.get("params", {})))
        return self._error(message, -32601, f"unknown method: {method}")

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "mem_observe":
            result = self.runtime.observe(
                ObservedEvent(
                    content=args["content"],
                    scope=args.get("scope", "global"),
                    kind=EventKind(args.get("kind", "user")),
                    actor=args.get("actor", "user"),
                    metadata=args.get("metadata") or {},
                )
            )
        elif name == "mem_think":
            result = self.runtime.think(
                ThinkRequest(
                    goal=args["goal"],
                    scope=args.get("scope", "global"),
                    budget_tokens=args.get("budget_tokens", 900),
                    task_state=args.get("task_state") or {},
                    intent=MemoryIntent(args["intent"]) if args.get("intent") else None,
                )
            )
        elif name == "mem_prepare":
            result = self.runtime.prepare_work(WorkPrepareRequest(**args))
        elif name == "mem_start":
            result = self.runtime.start_work(WorkStartRequest(**args))
        elif name == "mem_record":
            result = self.runtime.record_work_event(
                WorkEventRequest(**(args | {"kind": WorkEventKind(args["kind"])}))
            )
        elif name == "mem_finish":
            result = self.runtime.finish_work(WorkFinishRequest(**args))
        elif name == "mem_sleep":
            result = self.runtime.sleep(SleepRequest(**args))
        elif name == "mem_inspect":
            result = self.runtime.get_memory(args["memory_id"])
        elif name == "mem_audit":
            result = self.runtime.audit(scope=args.get("scope"), memory_id=args.get("memory_id"))
        elif name == "mem_trace":
            result = self.runtime.get_trace(args["trace_id"])
        elif name == "mem_error_book":
            result = self.runtime.error_book(args.get("scope", "global"), mode=args.get("mode", "flat"))
        elif name == "mem_lessons":
            result = self.runtime.list_lessons(args.get("scope", "global"))
        elif name == "mem_inbox":
            if args.get("review_id") and args.get("action"):
                result = self.runtime.update_inbox(
                    args["review_id"],
                    MemoryReviewUpdateRequest(
                        action=MemoryReviewAction(args["action"]),
                        actor="mcp",
                        reason=args.get("reason", ""),
                    ),
                )
            else:
                result = self.runtime.list_inbox(args.get("scope", "global"))
        elif name == "mem_eval_summary":
            result = self.runtime.run_eval(EvalRunRequest(scope=args.get("scope", "global"), name=args.get("name", "mcp")))
        elif name == "mem_setup":
            result = self.runtime.setup_plan(
                SetupRequest(
                    agent=args.get("agent", "all"),
                    dry_run=args.get("dry_run", True),
                    policy_mode=MemoryPolicyMode(args.get("policy_mode", "assist")),
                )
            )
        else:
            raise ValueError(f"unknown tool: {name}")
        return {"content": [{"type": "text", "text": self._json(result)}]}

    def _json(self, value: Any) -> str:
        if hasattr(value, "model_dump"):
            return value.model_dump_json(indent=2)
        if isinstance(value, list):
            return json.dumps([item.model_dump() if hasattr(item, "model_dump") else item for item in value], indent=2)
        return json.dumps(value, indent=2)

    def _result(self, message: dict[str, Any], result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message.get("id"), "result": result}

    def _error(self, message: dict[str, Any], code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": code, "message": text}}


def main() -> None:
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
