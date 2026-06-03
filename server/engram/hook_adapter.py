from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from .branding import DEFAULT_DB_PATH
from .common import now, redact_secrets
from .models import (
    MemoryPolicyMode,
    ProviderProfile,
    SleepRequest,
    WorkEventKind,
    WorkEventRequest,
    WorkFinishRequest,
    WorkPrepareRequest,
    WorkStartRequest,
)
from .project import project_context
from .service import MemoryRuntime
from .tool_registry import render_context_stats_table
from .version import __version__


class HookAdapter:
    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        policy_mode: MemoryPolicyMode | str = MemoryPolicyMode.ASSIST,
        emit_context: bool = True,
    ) -> None:
        self.runtime = MemoryRuntime(db_path)
        self.policy_mode = MemoryPolicyMode(policy_mode)
        self.emit_context = emit_context

    def run(self, event: str, agent: str, payload: dict[str, Any]) -> int:
        if not isinstance(payload, dict):
            payload = {}
        if self.policy_mode == MemoryPolicyMode.OFF:
            return 0
        event = event or str(payload.get("hook_event_name") or "")
        if self.policy_mode == MemoryPolicyMode.ADVISORY:
            return self._advisory(event)
        scope = self._scope(payload)
        if event in {"UserPromptSubmit", "SessionStart", "TaskStart"}:
            return self._prompt_submit(agent, scope, payload)
        if event == "PostToolUse":
            return self._tool_event(event, agent, scope, payload)
        if event == "PreToolUse":
            # No result yet: capture happens on PostToolUse only, never twice.
            return 0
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
            WorkPrepareRequest(
                goal=prompt or "Prepare engineering context",
                scope=scope,
                budget_tokens=1200,
                provider_profile=self._provider_profile(agent),
            )
        )
        if self.emit_context:
            print(context.workspace.context_packet)
            if context.workspace.context_stats:
                print(render_context_stats_table(context.workspace.context_stats), file=sys.stderr)
            if context.warnings:
                print("\n# Engram Warnings")
                for warning in context.warnings[:6]:
                    print(f"- [{warning.type.value} id={warning.id}] {warning.content}")
        return 0

    def _tool_event(self, event: str, agent: str, scope: str, payload: dict[str, Any]) -> int:
        tool_name = str(self._first(payload, ["tool_name", "name"]) or "tool")
        tool_input = self._first(payload, ["tool_input", "input", "parameters"]) or {}
        tool_response = self._first(payload, ["tool_response", "response", "result", "output"]) or {}
        kind = self._kind_for_tool(event, tool_name, tool_input, tool_response)
        session_id = self._load_session(self._session_key(payload))
        # Enforce the prepare-ran checkpoint BEFORE the capture filter so dropping
        # a read-only tool cannot silently bypass enforce mode.
        if not session_id and self.policy_mode == MemoryPolicyMode.ENFORCE:
            return self._policy_violation("engram_prepare has not run for this agent session")
        if not self._should_capture(tool_name, kind, tool_response):
            # Re-derivable navigation/read tools and routine successful commands
            # carry no engineering experience worth recalling: drop at the boundary.
            return 0
        if not session_id:
            start = self.runtime.start_work(WorkStartRequest(goal="Implicit hook session", scope=scope, agent=agent))
            session_id = start.session_id
        content = self._summarize_tool(tool_name, tool_input, tool_response, kind)
        files = self._files(tool_input)
        commands = self._commands(tool_name, tool_input)
        # Scan the command + full output (not just the clipped summary) for test
        # node ids so Lesson Card test linkage survives long logs.
        tests = self._tests(f"{content}\n{self._output_text(tool_response)[:20000]}")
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

    # Read-only / navigation tools produce facts that are re-derivable from the
    # repository; they are never engineering experience and must not be recalled.
    NEVER_CAPTURE_TOOLS = {
        "read",
        "grep",
        "glob",
        "ls",
        "todowrite",
        "todoread",
        "notebookread",
        "websearch",
        "webfetch",
        "task",
    }

    def _should_capture(self, tool_name: str, kind: WorkEventKind, tool_response: Any) -> bool:
        if tool_name.lower() in self.NEVER_CAPTURE_TOOLS:
            return False
        if kind == WorkEventKind.NOTE:
            # Unrecognized / non-signal tool event (covers read-only tools too).
            return False
        if kind == WorkEventKind.COMMAND_RUN:
            # Keep a command ONLY when it carries a failure signal. Default to drop
            # (so a payload with no exit code does not silently capture every
            # routine success — the real-world hook case). A non-zero exit or a
            # failure summary in the output keeps it.
            exit_code = self._exit_code(tool_response)
            if exit_code is not None and exit_code != 0:
                return True
            return self._has_test_failure_summary(self._output_text(tool_response).lower())
        return True

    def _stop(self, agent: str, scope: str, payload: dict[str, Any]) -> int:
        session_id = self._load_session(self._session_key(payload))
        if not session_id:
            if self.policy_mode == MemoryPolicyMode.ENFORCE:
                return self._policy_violation("engram_finish cannot run because no Engram work session exists")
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
                "Use engram_prepare before non-trivial work, engram_record for failures/decisions, "
                "and engram_finish before the final response."
            )
        return 0

    def _provider_profile(self, agent: str) -> ProviderProfile:
        normalized = agent.lower()
        if "claude" in normalized:
            return ProviderProfile.CLAUDE
        if "codex" in normalized:
            return ProviderProfile.CODEX
        if "cline" in normalized:
            return ProviderProfile.CLINE
        if "opencode" in normalized:
            return ProviderProfile.OPENCODE
        return ProviderProfile.GENERIC

    def _policy_violation(self, message: str) -> int:
        print(f"# Engram Policy Violation\n{message}", file=sys.stderr)
        return 2

    def _scope(self, payload: dict[str, Any]) -> str:
        explicit = os.getenv("ENGRAM_SCOPE")
        if explicit:
            return explicit
        cwd = (
            os.getenv("CLAUDE_PROJECT_DIR")
            or self._first(payload, ["cwd", "workspace", "project_dir", "root"])
            or os.getcwd()
        )
        return project_context(cwd).scope

    def _session_key(self, payload: dict[str, Any]) -> str:
        return str(self._first(payload, ["session_id", "conversation_id", "task_id"]) or "default")

    def _remember_session(self, key: str, session_id: str) -> None:
        self.runtime.db.execute(
            """
            INSERT INTO hook_sessions(session_key, session_id, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(session_key) DO UPDATE SET
              session_id = excluded.session_id,
              updated_at = excluded.updated_at
            """,
            (key, session_id, now()),
        )

    def _load_session(self, key: str) -> str | None:
        rows = self.runtime.db.query("SELECT session_id FROM hook_sessions WHERE session_key = ?", (key,))
        return str(rows[0]["session_id"]) if rows else None

    def _summarize_tool(self, tool_name: str, tool_input: Any, tool_response: Any, kind: WorkEventKind) -> str:
        # Store a compact, redacted description of what happened — never the raw
        # tool I/O dump (which leaks secrets and floods recall with noise).
        name = tool_name.lower()
        if kind == WorkEventKind.FILE_REFERENCED:
            files = self._files(tool_input)
            target = ", ".join(files) if files else "files"
            verb = "Wrote" if name == "write" else "Edited"
            return f"{verb} {target}"
        if name in {"bash", "shell", "terminal"}:
            command = redact_secrets(str(self._first(tool_input, ["command", "cmd"]) or "")).strip()
            exit_code = self._exit_code(tool_response)
            header = f"Ran: {command}" if command else "Ran shell command"
            if exit_code is not None:
                header += f" (exit {exit_code})"
            tail = redact_secrets(self._clip_tail(self._output_text(tool_response), 600))
            return f"{header}\n{tail}" if tail else header
        snippet = redact_secrets(self._clip(self._output_text(tool_response), 300))
        return f"{tool_name}: {snippet}" if snippet else tool_name

    def _kind_for_tool(self, event: str, tool_name: str, tool_input: Any, tool_response: Any) -> WorkEventKind:
        name = tool_name.lower()
        if name in {"bash", "shell", "terminal"}:
            output_text = self._output_text(tool_response)
            command_text = str(self._first(tool_input, ["command", "cmd"]) or "")
            haystack = f"{command_text}\n{output_text}".lower()
            exit_code = self._exit_code(tool_response)
            looks_like_test = "pytest" in haystack or " test" in haystack or "tests/" in haystack
            # An explicit non-zero exit is the strongest, most trustworthy failure
            # signal and applies to any command.
            if exit_code is not None and exit_code != 0:
                return WorkEventKind.TEST_FAILED if looks_like_test else WorkEventKind.COMMAND_RUN
            # Pass/fail SUMMARY TEXT is only trusted inside a test context, so a
            # plain command whose output happens to contain "passed"/"3 failed"
            # (git log, linters, deploy scripts) is not misread as a test result.
            if looks_like_test:
                if self._has_test_failure_summary(output_text.lower()):
                    return WorkEventKind.TEST_FAILED
                if self._has_test_pass_summary(output_text.lower()):
                    return WorkEventKind.TEST_PASSED
            return WorkEventKind.COMMAND_RUN
        if name in {"edit", "multiedit", "write"}:
            return WorkEventKind.FILE_REFERENCED
        return WorkEventKind.NOTE

    def _output_text(self, tool_response: Any) -> str:
        # Full (untruncated) textual output so test pass/fail summaries at the
        # tail are not clipped away before classification.
        if isinstance(tool_response, str):
            return tool_response
        if isinstance(tool_response, dict):
            parts: list[str] = []
            for key in ("output", "stdout", "stderr", "result", "content", "text", "message"):
                value = tool_response.get(key)
                if isinstance(value, str):
                    parts.append(value)
                elif value is not None:
                    parts.append(json.dumps(value, default=str))
            if parts:
                return "\n".join(parts)
            return json.dumps(tool_response, default=str)
        return str(tool_response)

    def _clip_tail(self, text: str, limit: int) -> str:
        text = text.strip()
        return text if len(text) <= limit else "...[truncated]" + text[-limit:]

    def _exit_code(self, value: Any) -> int | None:
        if isinstance(value, dict):
            for key in ("exit_code", "exitCode", "status", "returncode"):
                raw = value.get(key)
                if isinstance(raw, int):
                    return raw
                if isinstance(raw, str) and raw.isdigit():
                    return int(raw)
        return None

    def _has_test_pass_summary(self, content: str) -> bool:
        return bool(re.search(r"\b\d+\s+passed\b", content) or re.search(r"=+\s*passed\s+in\s+", content))

    def _has_test_failure_summary(self, content: str) -> bool:
        # Require a NON-ZERO failure count so a green summary that reports
        # "0 failed" (jest/CI style) is not mistaken for a failure.
        return bool(re.search(r"\b[1-9]\d*\s+failed\b", content) or "traceback (most recent call last)" in content)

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
        return [redact_secrets(str(command))] if command else []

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
    parser = argparse.ArgumentParser(prog=Path(sys.argv[0]).name or "engram-hook")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("event", nargs="?", default="")
    parser.add_argument("--agent", default=os.getenv("ENGRAM_AGENT", "generic"))
    parser.add_argument("--db", default=os.getenv("ENGRAM_DB_PATH", DEFAULT_DB_PATH))
    parser.add_argument(
        "--policy",
        choices=[mode.value for mode in MemoryPolicyMode],
        default=os.getenv("ENGRAM_POLICY_MODE", MemoryPolicyMode.ASSIST.value),
    )
    args = parser.parse_args()
    raw = sys.stdin.read().strip()
    try:
        payload = json.loads(raw) if raw else {}
    except (json.JSONDecodeError, ValueError):
        # A malformed hook payload must never crash the agent's turn.
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    raise SystemExit(HookAdapter(args.db, args.policy).run(args.event, args.agent, payload))


if __name__ == "__main__":
    main()
