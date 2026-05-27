from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .models import (
    MemoryPolicyMode,
    SleepRequest,
    WorkEventKind,
    WorkEventRequest,
    WorkFinishRequest,
    WorkPrepareRequest,
    WorkStartRequest,
)
from .service import MemoryRuntime


class HookAdapter:
    def __init__(
        self,
        db_path: str | Path = ".mem/mem.sqlite3",
        policy_mode: MemoryPolicyMode | str = MemoryPolicyMode.ASSIST,
    ) -> None:
        self.runtime = MemoryRuntime(db_path)
        self.session_file = Path(".mem/hook_sessions.json")
        self.policy_mode = MemoryPolicyMode(policy_mode)

    def run(self, event: str, agent: str, payload: dict[str, Any]) -> int:
        if self.policy_mode == MemoryPolicyMode.OFF:
            return 0
        event = event or str(payload.get("hook_event_name") or "")
        if self.policy_mode == MemoryPolicyMode.ADVISORY:
            return self._advisory(event)
        scope = self._scope(payload)
        if event in {"UserPromptSubmit", "SessionStart", "TaskStart"}:
            return self._prompt_submit(agent, scope, payload)
        if event in {"PostToolUse", "PreToolUse"}:
            return self._tool_event(event, agent, scope, payload)
        if event in {"Stop", "SessionEnd"}:
            return self._stop(agent, scope, payload)
        if event == "PreCompact":
            self.runtime.sleep(SleepRequest(scope=scope))
            return 0
        return 0

    def _prompt_submit(self, agent: str, scope: str, payload: dict[str, Any]) -> int:
        prompt = self._first(payload, ["prompt", "user_prompt", "message", "input"]) or ""
        session_key = self._session_key(payload)
        start = self.runtime.start_work(WorkStartRequest(goal=prompt or "Agent session", scope=scope, agent=agent))
        self._remember_session(session_key, start.session_id)
        context = self.runtime.prepare_work(
            WorkPrepareRequest(goal=prompt or "Prepare engineering context", scope=scope, budget_tokens=1200)
        )
        print(context.workspace.context_packet)
        if context.warnings:
            print("\n# Mem Warnings")
            for warning in context.warnings[:6]:
                print(f"- [{warning.type.value} id={warning.id}] {warning.content}")
        return 0

    def _tool_event(self, event: str, agent: str, scope: str, payload: dict[str, Any]) -> int:
        session_id = self._load_session(self._session_key(payload))
        if not session_id:
            if self.policy_mode == MemoryPolicyMode.ENFORCE:
                return self._policy_violation("mem_prepare has not run for this agent session")
            start = self.runtime.start_work(WorkStartRequest(goal="Implicit hook session", scope=scope, agent=agent))
            session_id = start.session_id
        tool_name = str(self._first(payload, ["tool_name", "name"]) or "tool")
        tool_input = self._first(payload, ["tool_input", "input", "parameters"]) or {}
        tool_response = self._first(payload, ["tool_response", "response", "result", "output"]) or {}
        content = self._summarize_tool(tool_name, tool_input, tool_response)
        kind = self._kind_for_tool(event, tool_name, tool_input, tool_response)
        files = self._files(tool_input)
        commands = self._commands(tool_name, tool_input)
        tests = self._tests(content)
        self.runtime.record_work_event(
            WorkEventRequest(
                session_id=session_id,
                kind=kind,
                content=content,
                files=files,
                commands=commands,
                tests=tests,
                metadata={"hook_event": event, "agent": agent, "tool_name": tool_name},
            )
        )
        return 0

    def _stop(self, agent: str, scope: str, payload: dict[str, Any]) -> int:
        session_id = self._load_session(self._session_key(payload))
        if not session_id:
            if self.policy_mode == MemoryPolicyMode.ENFORCE:
                return self._policy_violation("mem_finish cannot run because no Engram work session exists")
            return 0
        outcome = self._first(payload, ["response", "final_response", "message", "summary"]) or "Agent turn stopped."
        self.runtime.finish_work(
            WorkFinishRequest(
                session_id=session_id,
                outcome=str(outcome),
                success=True,
                metadata={"hook_event": "Stop", "agent": agent, "scope": scope},
            )
        )
        return 0

    def _advisory(self, event: str) -> int:
        if event in {"UserPromptSubmit", "SessionStart", "TaskStart"}:
            print(
                "# Engram Advisory\n"
                "Use mem_prepare before non-trivial work, mem_record for failures/decisions, "
                "and mem_finish before the final response."
            )
        return 0

    def _policy_violation(self, message: str) -> int:
        print(f"# Engram Policy Violation\n{message}", file=sys.stderr)
        return 2

    def _scope(self, payload: dict[str, Any]) -> str:
        explicit = os.getenv("MEM_SCOPE")
        if explicit:
            return explicit
        cwd = (
            os.getenv("CLAUDE_PROJECT_DIR")
            or self._first(payload, ["cwd", "workspace", "project_dir", "root"])
            or os.getcwd()
        )
        return Path(str(cwd)).resolve().name

    def _session_key(self, payload: dict[str, Any]) -> str:
        return str(self._first(payload, ["session_id", "conversation_id", "task_id"]) or "default")

    def _remember_session(self, key: str, session_id: str) -> None:
        self.session_file.parent.mkdir(parents=True, exist_ok=True)
        data = self._read_sessions()
        data[key] = session_id
        self.session_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _load_session(self, key: str) -> str | None:
        return self._read_sessions().get(key)

    def _read_sessions(self) -> dict[str, str]:
        if not self.session_file.exists():
            return {}
        try:
            return json.loads(self.session_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    def _summarize_tool(self, tool_name: str, tool_input: Any, tool_response: Any) -> str:
        input_text = self._clip(json.dumps(tool_input, sort_keys=True, default=str), 700)
        response_text = self._clip(json.dumps(tool_response, sort_keys=True, default=str), 900)
        return f"{tool_name} input: {input_text}\n{tool_name} output: {response_text}"

    def _kind_for_tool(self, event: str, tool_name: str, tool_input: Any, tool_response: Any) -> WorkEventKind:
        content = self._summarize_tool(tool_name, tool_input, tool_response).lower()
        if tool_name.lower() in {"bash", "shell", "terminal"}:
            if any(marker in content for marker in ["failed", "error", "exit code 1", "exit_code\": 1", "traceback"]):
                return WorkEventKind.TEST_FAILED if "test" in content or "pytest" in content else WorkEventKind.COMMAND_RUN
            if "passed" in content or "10 passed" in content:
                return WorkEventKind.TEST_PASSED
            return WorkEventKind.COMMAND_RUN
        if tool_name.lower() in {"edit", "multiedit", "write"}:
            return WorkEventKind.FILE_REFERENCED
        return WorkEventKind.NOTE

    def _files(self, value: Any) -> list[str]:
        found: list[str] = []
        self._collect_files(value, found)
        return sorted(set(found))[:20]

    def _collect_files(self, value: Any, found: list[str]) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"file_path", "path", "filepath"} and isinstance(item, str):
                    found.append(item)
                self._collect_files(item, found)
        elif isinstance(value, list):
            for item in value:
                self._collect_files(item, found)

    def _commands(self, tool_name: str, value: Any) -> list[str]:
        if tool_name.lower() not in {"bash", "shell", "terminal"}:
            return []
        command = self._first(value, ["command", "cmd"])
        return [str(command)] if command else []

    def _tests(self, content: str) -> list[str]:
        tests = []
        for token in content.split():
            if "test" in token.lower() and ("::" in token or token.endswith(".py") or token.endswith(".ts")):
                tests.append(token.strip("\"',"))
        return sorted(set(tests))[:20]

    def _first(self, value: Any, keys: list[str]) -> Any:
        if isinstance(value, dict):
            for key in keys:
                if key in value:
                    return value[key]
            for item in value.values():
                result = self._first(item, keys)
                if result is not None:
                    return result
        elif isinstance(value, list):
            for item in value:
                result = self._first(item, keys)
                if result is not None:
                    return result
        return None

    def _clip(self, text: str, limit: int) -> str:
        return text if len(text) <= limit else text[:limit] + "...[truncated]"


def main() -> None:
    parser = argparse.ArgumentParser(prog="mem-hook")
    parser.add_argument("event", nargs="?", default="")
    parser.add_argument("--agent", default=os.getenv("MEM_AGENT", "generic"))
    parser.add_argument("--db", default=os.getenv("MEM_DB_PATH", ".mem/mem.sqlite3"))
    parser.add_argument(
        "--policy",
        choices=[mode.value for mode in MemoryPolicyMode],
        default=os.getenv("MEM_POLICY_MODE", MemoryPolicyMode.ASSIST.value),
    )
    args = parser.parse_args()
    raw = sys.stdin.read().strip()
    payload = json.loads(raw) if raw else {}
    raise SystemExit(HookAdapter(args.db, args.policy).run(args.event, args.agent, payload))


if __name__ == "__main__":
    main()
