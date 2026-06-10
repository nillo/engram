from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .branding import DEFAULT_DB_PATH
from .common import now, redact_secrets
from .models import (
    HookReinjectMode,
    LessonCard,
    MemoryIntent,
    MemoryPolicyMode,
    PacketStyle,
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
    # Speak-once policy: one full packet per agent session, then silence unless
    # a high-signal delta or a known-failure match earns another emission.
    FULL_PACKET_BUDGET = 1200
    DELTA_PACKET_BUDGET = 300
    DELTA_MIN_SCORE = 0.5
    DELTA_MIN_LESSON_SCORE = 6
    DELTA_INJECTIONS_PER_SESSION = 5
    REACTIVE_CARDS_PER_SESSION = 5
    REACTIVE_CARD_MAX_CHARS = 600
    # Claude Code caps hook output at 10,000 chars; beyond that the packet is
    # replaced by a file pointer the model may never read.
    STDOUT_CLAMP_CHARS = 9_800
    SESSION_FRESH_HOURS = 12

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        policy_mode: MemoryPolicyMode | str = MemoryPolicyMode.ASSIST,
        emit_context: bool = True,
        reinject: HookReinjectMode | str = HookReinjectMode.DELTA,
    ) -> None:
        self.runtime = MemoryRuntime(db_path)
        self.policy_mode = MemoryPolicyMode(policy_mode)
        self.emit_context = emit_context
        self.reinject = HookReinjectMode(reinject)

    def run(self, event: str, agent: str, payload: dict[str, Any]) -> int:
        if not isinstance(payload, dict):
            payload = {}
        if self.policy_mode == MemoryPolicyMode.OFF:
            return 0
        event = event or str(payload.get("hook_event_name") or "")
        if self.policy_mode == MemoryPolicyMode.ADVISORY:
            return self._advisory(event, self._session_key(payload))
        scope = self._scope(payload)
        if event in {"UserPromptSubmit", "SessionStart", "TaskStart"}:
            return self._prompt_submit(event, agent, scope, payload)
        if event in {"PostToolUse", "PostToolUseFailure"}:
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

    # ------------------------------------------------------------------
    # Prompt / session-start injection
    # ------------------------------------------------------------------

    def _prompt_submit(self, event: str, agent: str, scope: str, payload: dict[str, Any]) -> int:
        prompt = self._first(payload, ["prompt", "user_prompt", "message", "input"]) or ""
        session_key = self._session_key(payload)
        session_id, created = self._ensure_session(session_key, scope, agent, prompt or "Agent session")
        if event == "SessionStart":
            # The agent context may have just been wiped (startup/resume/compact):
            # forget what was injected and speak the full packet again.
            self._clear_ledger(session_key)
            return self._inject_full(agent, scope, prompt, session_key, session_id)
        self._bump_prompt_count(session_key)
        row = self._hook_session_row(session_key)
        first_injection = created or row is None or row["injected_at"] is None
        if first_injection:
            return self._inject_full(agent, scope, prompt, session_key, session_id)
        if self.reinject == HookReinjectMode.OFF:
            return 0
        if self.reinject == HookReinjectMode.FULL:
            return self._inject_full(agent, scope, prompt, session_key, session_id, claim_required=False)
        return self._inject_delta(agent, scope, prompt, session_key, session_id)

    def _inject_full(
        self,
        agent: str,
        scope: str,
        prompt: str,
        session_key: str,
        session_id: str,
        claim_required: bool = True,
    ) -> int:
        # Claim-then-speak: parallel hook processes race, and INSERT OR IGNORE
        # is the atomic decision about who gets to print the start packet.
        if claim_required and not self._claim(session_key, "packet", "full"):
            return 0
        context = self.runtime.prepare_work(
            WorkPrepareRequest(
                goal=prompt or "Prepare engineering context",
                scope=scope,
                session_id=session_id,
                budget_tokens=self.FULL_PACKET_BUDGET,
                intent=MemoryIntent.WORKING_AND_ERRORS,
                packet_style=PacketStyle.SLIM,
                provider_profile=self._provider_profile(agent),
            )
        )
        self._mark_injected(session_key)
        packet = context.workspace.context_packet
        self._ledger_workspace(session_key, context.workspace.id, [item.memory.id for item in context.workspace.memories], context.workspace.lesson_ids)
        if self.emit_context and packet:
            self._emit(packet)
            self._emit_stats(context, session_key, dedup_suppressed=0)
        return 0

    def _inject_delta(self, agent: str, scope: str, prompt: str, session_key: str, session_id: str) -> int:
        if self._ledger_count(session_key, "delta") >= self.DELTA_INJECTIONS_PER_SESSION:
            return 0
        excluded_memories, excluded_lessons = self._ledgered_ids(session_key)
        context = self.runtime.prepare_work(
            WorkPrepareRequest(
                goal=prompt or "Prepare engineering context",
                scope=scope,
                session_id=session_id,
                # The small budget is the per-prompt noise cap: a couple of
                # lines of genuinely new high-signal memory, or nothing.
                budget_tokens=self.DELTA_PACKET_BUDGET,
                intent=MemoryIntent.WORKING_AND_ERRORS,
                packet_style=PacketStyle.SLIM,
                excluded_memory_ids=excluded_memories,
                excluded_lesson_ids=excluded_lessons,
                min_score=self.DELTA_MIN_SCORE,
                min_lesson_score=self.DELTA_MIN_LESSON_SCORE,
                provider_profile=self._provider_profile(agent),
            )
        )
        packet = context.workspace.context_packet
        if not packet:
            return 0
        memory_ids = [item.memory.id for item in context.workspace.memories]
        lesson_ids = context.workspace.lesson_ids
        if not self._claim_items(session_key, memory_ids, lesson_ids):
            # Everything in this packet was already claimed by a racing process.
            return 0
        self._claim_items(session_key, self._lesson_source_memory_ids(lesson_ids), [])
        self._claim(session_key, "delta", context.workspace.id)
        if self.emit_context:
            self._emit(packet)
            self._emit_stats(context, session_key, dedup_suppressed=len(excluded_memories) + len(excluded_lessons))
        return 0

    # ------------------------------------------------------------------
    # Tool events + reactive anti-repeat card
    # ------------------------------------------------------------------

    def _tool_event(self, event: str, agent: str, scope: str, payload: dict[str, Any]) -> int:
        tool_name = str(self._first(payload, ["tool_name", "name"]) or "tool")
        tool_input = self._first(payload, ["tool_input", "input", "parameters"]) or {}
        tool_response = self._first(payload, ["tool_response", "response", "result", "output", "error"]) or {}
        forced_failure = event == "PostToolUseFailure"
        kind = self._kind_for_tool(event, tool_name, tool_input, tool_response)
        if forced_failure and kind == WorkEventKind.NOTE:
            # The tool itself errored/timed out: that is a failure signal even
            # when the tool is not one the classifier recognises.
            kind = WorkEventKind.COMMAND_RUN
        session_key = self._session_key(payload)
        session_id = self._load_session(session_key)
        # Enforce the prepare-ran checkpoint BEFORE the capture filter so dropping
        # a read-only tool cannot silently bypass enforce mode.
        if not session_id and self.policy_mode == MemoryPolicyMode.ENFORCE:
            return self._policy_violation("engram_prepare has not run for this agent session")
        if not forced_failure and not self._should_capture(tool_name, kind, tool_response):
            # Re-derivable navigation/read tools and routine successful commands
            # carry no engineering experience worth recalling: drop at the boundary.
            return 0
        if not session_id:
            start = self.runtime.start_work(WorkStartRequest(goal="Implicit hook session", scope=scope, agent=agent))
            session_id = start.session_id
            self._remember_session(session_key, session_id)
        content = self._summarize_tool(tool_name, tool_input, tool_response, kind)
        files = self._files(tool_input)
        commands = self._commands(tool_name, tool_input)
        # Scan the command + full output (not just the clipped summary) for test
        # node ids so Lesson Card test linkage survives long logs.
        tests = self._tests(f"{content}\n{self._output_text(tool_response)[:20000]}")
        failure_signal = forced_failure or kind == WorkEventKind.TEST_FAILED
        if not failure_signal and kind == WorkEventKind.COMMAND_RUN:
            exit_code = self._exit_code(tool_response)
            failure_signal = (exit_code is not None and exit_code != 0) or self._has_test_failure_summary(
                self._output_text(tool_response).lower()
            )
        card_json: str | None = None
        if failure_signal and self.emit_context:
            # Match BEFORE record_work_event persists this failure's own lesson,
            # so the card can only come from experience that predates this session.
            card_json = self._reactive_card(event, scope, session_key, session_id, content, files)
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
        if card_json:
            print(card_json)
        return 0

    def _reactive_card(
        self,
        event: str,
        scope: str,
        session_key: str,
        session_id: str,
        failure_text: str,
        files: list[str],
    ) -> str | None:
        if self._ledger_count(session_key, "reactive") >= self.REACTIVE_CARDS_PER_SESSION:
            return None
        before = self._session_created_at(session_id)
        lessons = self.runtime.find_lessons_for_failure(scope, failure_text, files=files, before=before, limit=1)
        if not lessons:
            return None
        lesson = lessons[0]
        # 'reactive' is a distinct ledger kind: a lesson already shown in the
        # start packet may still speak ONCE at the moment its failure recurs,
        # but never twice as a card.
        if not self._claim(session_key, "reactive", lesson.id):
            return None
        card = self._render_reactive_card(lesson)
        return json.dumps(
            {
                "hookSpecificOutput": {"hookEventName": event, "additionalContext": card},
                "suppressOutput": True,
            }
        )

    def _render_reactive_card(self, lesson: LessonCard) -> str:
        seen = f"seen {lesson.hit_count}x" if lesson.hit_count else "seen before"
        parts = [f"Engram: known failure ({seen}): {lesson.warning or lesson.failure}"]
        if lesson.wrong_approach:
            parts.append(f"Avoid: {lesson.wrong_approach}")
        if lesson.cause:
            parts.append(f"Cause: {lesson.cause}")
        if lesson.fix:
            parts.append(f"Fix: {lesson.fix}")
        if lesson.proof_tests:
            parts.append(f"Proof: {', '.join(lesson.proof_tests[:2])}")
        card = " / ".join(parts)
        if len(card) > self.REACTIVE_CARD_MAX_CHARS:
            card = card[: self.REACTIVE_CARD_MAX_CHARS - 3] + "..."
        return card

    # ------------------------------------------------------------------
    # Stop / advisory
    # ------------------------------------------------------------------

    def _stop(self, agent: str, scope: str, payload: dict[str, Any]) -> int:
        session_id = self._load_session(self._session_key(payload))
        if not session_id:
            if self.policy_mode == MemoryPolicyMode.ENFORCE:
                return self._policy_violation("engram_finish cannot run because no Engram work session exists")
            return 0
        self.runtime.finish_work(
            WorkFinishRequest(
                session_id=session_id,
                # Neutral constant: the agent's final prose is not an outcome
                # signal and must not be minted into FIX memories or lessons.
                outcome="Agent turn stopped.",
                success=self._derive_success(session_id),
                metadata={"hook_event": "Stop", "agent": agent, "scope": scope},
            )
        )
        return 0

    def _derive_success(self, session_id: str) -> bool | None:
        # Last test signal wins: fail->pass is a success, pass->fail a failure,
        # and a session with no test evidence carries no outcome signal at all.
        rows = self.runtime.db.query(
            """
            SELECT kind FROM work_events
            WHERE session_id = ? AND kind IN ('test_failed', 'test_passed')
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (session_id,),
        )
        if not rows:
            return None
        return rows[0]["kind"] == WorkEventKind.TEST_PASSED.value

    def _advisory(self, event: str, session_key: str) -> int:
        if event in {"UserPromptSubmit", "SessionStart", "TaskStart"} and self._claim(session_key, "advisory", "printed"):
            print(
                "# Engram Advisory\n"
                "Use engram_prepare before non-trivial work, engram_record for failures/decisions, "
                "and engram_finish before the final response."
            )
        return 0

    # ------------------------------------------------------------------
    # Session + ledger plumbing
    # ------------------------------------------------------------------

    def _ensure_session(self, session_key: str, scope: str, agent: str, goal: str) -> tuple[str, bool]:
        existing = self._load_session(session_key)
        if existing:
            rows = self.runtime.db.query(
                "SELECT status, updated_at FROM work_sessions WHERE id = ?",
                (existing,),
            )
            if rows and rows[0]["status"] == "active" and self._is_fresh(rows[0]["updated_at"]):
                return existing, False
        start = self.runtime.start_work(WorkStartRequest(goal=goal, scope=scope, agent=agent))
        self._remember_session(session_key, start.session_id)
        # A stale mapping means a stale ledger: the "default" session_key
        # fallback must not turn into one eternal session that never re-injects.
        self._clear_ledger(session_key)
        return start.session_id, True

    def _is_fresh(self, updated_at: str | None) -> bool:
        parsed = self._parse_time(updated_at)
        if parsed is None:
            return True
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return datetime.now(UTC) - parsed < timedelta(hours=self.SESSION_FRESH_HOURS)

    def _parse_time(self, value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    def _session_created_at(self, session_id: str) -> str | None:
        rows = self.runtime.db.query("SELECT created_at FROM work_sessions WHERE id = ?", (session_id,))
        return str(rows[0]["created_at"]) if rows else None

    def _hook_session_row(self, session_key: str) -> Any | None:
        rows = self.runtime.db.query("SELECT * FROM hook_sessions WHERE session_key = ?", (session_key,))
        return rows[0] if rows else None

    def _mark_injected(self, session_key: str) -> None:
        self.runtime.db.execute(
            "UPDATE hook_sessions SET injected_at = ?, updated_at = ? WHERE session_key = ?",
            (now(), now(), session_key),
        )

    def _bump_prompt_count(self, session_key: str) -> None:
        self.runtime.db.execute(
            "UPDATE hook_sessions SET prompt_count = prompt_count + 1, updated_at = ? WHERE session_key = ?",
            (now(), session_key),
        )

    def _claim(self, session_key: str, kind: str, item_id: str) -> bool:
        cursor = self.runtime.db.execute(
            "INSERT OR IGNORE INTO hook_injections(session_key, kind, item_id, created_at) VALUES (?, ?, ?, ?)",
            (session_key, kind, item_id, now()),
        )
        return cursor.rowcount == 1

    def _claim_items(self, session_key: str, memory_ids: list[str], lesson_ids: list[str]) -> int:
        newly = 0
        for memory_id in memory_ids:
            if self._claim(session_key, "memory", memory_id):
                newly += 1
        for lesson_id in lesson_ids:
            if self._claim(session_key, "lesson", lesson_id):
                newly += 1
        return newly

    def _ledger_workspace(self, session_key: str, workspace_id: str, memory_ids: list[str], lesson_ids: list[str]) -> None:
        # A lesson line already carries its source memories' content, so those
        # memories count as injected too — otherwise they resurface in the next
        # delta pass the moment their lesson is excluded.
        covered = self._lesson_source_memory_ids(lesson_ids)
        self._claim_items(session_key, [*memory_ids, *covered], lesson_ids)
        self._claim(session_key, "emitted", workspace_id)

    def _lesson_source_memory_ids(self, lesson_ids: list[str]) -> list[str]:
        ids: list[str] = []
        for lesson_id in lesson_ids:
            rows = self.runtime.db.query(
                "SELECT source_memory_ids_json FROM lesson_cards WHERE id = ?",
                (lesson_id,),
            )
            if rows and rows[0]["source_memory_ids_json"]:
                ids.extend(str(item) for item in json.loads(rows[0]["source_memory_ids_json"]))
        return ids

    def _ledgered_ids(self, session_key: str) -> tuple[list[str], list[str]]:
        rows = self.runtime.db.query(
            "SELECT kind, item_id FROM hook_injections WHERE session_key = ? AND kind IN ('memory', 'lesson', 'reactive')",
            (session_key,),
        )
        memories = [str(row["item_id"]) for row in rows if row["kind"] == "memory"]
        # Lessons shown reactively count as seen for future packet exclusion.
        lessons = [str(row["item_id"]) for row in rows if row["kind"] in {"lesson", "reactive"}]
        return memories, lessons

    def _ledger_count(self, session_key: str, kind: str) -> int:
        rows = self.runtime.db.query(
            "SELECT COUNT(*) AS n FROM hook_injections WHERE session_key = ? AND kind = ?",
            (session_key, kind),
        )
        return int(rows[0]["n"]) if rows else 0

    def _clear_ledger(self, session_key: str) -> None:
        self.runtime.db.execute("DELETE FROM hook_injections WHERE session_key = ?", (session_key,))

    # ------------------------------------------------------------------
    # Output
    # ------------------------------------------------------------------

    def _emit(self, text: str) -> None:
        if len(text) > self.STDOUT_CLAMP_CHARS:
            text = text[: self.STDOUT_CLAMP_CHARS] + "\n...[engram packet truncated]"
        print(text)

    def _emit_stats(self, context: Any, session_key: str, dedup_suppressed: int) -> None:
        stats = context.workspace.context_stats
        if not stats:
            return
        stats.dedup_suppressed = dedup_suppressed
        stats.injection_count = (
            self._ledger_count(session_key, "emitted")
            + self._ledger_count(session_key, "delta")
            + self._ledger_count(session_key, "reactive")
        )
        stats.injected_tokens_session_total = self._injected_tokens_total(session_key, stats.provider_profile)
        print(render_context_stats_table(stats), file=sys.stderr)

    def _injected_tokens_total(self, session_key: str, provider_profile: ProviderProfile) -> int:
        rows = self.runtime.db.query(
            """
            SELECT w.packet AS packet FROM hook_injections hi
            JOIN workspaces w ON w.id = hi.item_id
            WHERE hi.session_key = ? AND hi.kind IN ('emitted', 'delta')
            """,
            (session_key,),
        )
        total = 0
        for row in rows:
            tokens, _ = self.runtime.context_meter.estimate_tokens(str(row["packet"]), provider_profile)
            total += tokens
        return total

    # ------------------------------------------------------------------
    # Classification helpers (unchanged behavior)
    # ------------------------------------------------------------------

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
            # A tool-level failure event is a failure even when no exit code
            # survived into the payload.
            if event == "PostToolUseFailure":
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
            for key in ("output", "stdout", "stderr", "result", "content", "text", "message", "error"):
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
    parser.add_argument(
        "--reinject",
        choices=[mode.value for mode in HookReinjectMode],
        default=os.getenv("ENGRAM_HOOK_REINJECT", HookReinjectMode.DELTA.value),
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
    raise SystemExit(HookAdapter(args.db, args.policy, reinject=args.reinject).run(args.event, args.agent, payload))


if __name__ == "__main__":
    main()
