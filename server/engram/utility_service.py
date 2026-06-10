from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from .common import ENGRAM_BLOCK_END, ENGRAM_BLOCK_START, new_id, now
from .context import ContextService
from .db import Database, dumps, loads
from .embedding import cosine, embedder_metadata
from .models import (
    CommitRequest,
    EventKind,
    EvidenceClass,
    EvalMetric,
    EvalRun,
    EvalRunRequest,
    LinkType,
    LifecycleState,
    LessonCard,
    LessonPack,
    LessonPackImportResult,
    MemoryCandidate,
    MemoryFeedbackRecord,
    MemoryFeedbackRequest,
    MemoryFeedbackSignal,
    MemoryIntent,
    MemoryMutationAction,
    MemoryMutationRecord,
    MemoryPolicyMode,
    MemoryReviewAction,
    MemoryReviewItem,
    MemoryReviewUpdateRequest,
    MemoryRecord,
    MemoryUpdateRequest,
    MemoryType,
    ObserveResponse,
    ObservedEvent,
    RecallCandidate,
    SleepRequest,
    SleepResponse,
    SetupPlan,
    SetupRequest,
    ThinkRequest,
    WorkContext,
    WorkEventKind,
    WorkEventRequest,
    WorkEventResponse,
    WorkFinishRequest,
    WorkPrepareRequest,
    WorkStartRequest,
    WorkStartResponse,
    Workspace,
    FragilityItem,
)
from .project import project_metadata


class UtilityService(ContextService):
    def _classify_intent(self, task_state: dict[str, Any]) -> MemoryIntent:
        event = str(task_state.get("hook_event") or "").lower()
        last_result = str(task_state.get("last_result_type") or task_state.get("result_type") or "").lower()
        mode = str(task_state.get("mode") or "").lower()
        if last_result in {"skip", "none"}:
            return MemoryIntent.SKIP
        if event in {"precompact", "handoff"} or last_result == "handoff":
            return MemoryIntent.FULL
        if any(marker in last_result for marker in ["error", "retry", "failed"]) or "error" in mode:
            return MemoryIntent.WORKING_AND_ERRORS
        if last_result == "tool_call" or event in {"posttooluse", "pretooluse"}:
            return MemoryIntent.WORKING_ONLY
        return MemoryIntent.FULL


    def _intent_types(self, intent: MemoryIntent) -> set[str] | None:
        if intent == MemoryIntent.FULL:
            return None
        base = {
            MemoryType.WARNING.value,
            MemoryType.USER_CORRECTION.value,
            MemoryType.REJECTED_APPROACH.value,
            MemoryType.OPEN_LOOP.value,
            MemoryType.DECISION.value,
            MemoryType.FIX.value,
            MemoryType.TEST.value,
            MemoryType.COMMAND.value,
            MemoryType.FILE.value,
        }
        if intent == MemoryIntent.WORKING_ONLY:
            return base
        if intent == MemoryIntent.WORKING_AND_ERRORS:
            return base | {MemoryType.ERROR.value, MemoryType.PREFERENCE.value, MemoryType.FACT.value, MemoryType.SKILL.value}
        return set()


    def _evidence_class(self, candidate: MemoryCandidate, source_event_id: str | None) -> EvidenceClass:
        trusted = candidate.metadata.get("_engram_trusted_evidence") is True
        explicit = candidate.metadata.get("evidence_class") if trusted else None
        if explicit:
            return EvidenceClass(str(explicit))
        work_kind = candidate.metadata.get("work_kind") if trusted else None
        if work_kind == WorkEventKind.TEST_PASSED.value:
            return EvidenceClass.TEST_PROVEN
        if work_kind in {WorkEventKind.TEST_FAILED.value, WorkEventKind.COMMAND_RUN.value}:
            return EvidenceClass.TOOL_OBSERVED
        if work_kind == WorkEventKind.USER_CORRECTION.value:
            return EvidenceClass.USER_STATED
        if work_kind == WorkEventKind.TASK_COMPLETED.value:
            return EvidenceClass.OUTCOME_CONFIRMED
        if source_event_id:
            rows = self.db.query("SELECT kind, actor FROM events WHERE id = ?", (source_event_id,))
            if rows:
                kind = rows[0]["kind"]
                actor = rows[0]["actor"]
                if kind == "user" or actor == "user":
                    return EvidenceClass.USER_STATED
                if kind == "tool":
                    return EvidenceClass.TOOL_OBSERVED
                if kind == "outcome":
                    return EvidenceClass.OUTCOME_CONFIRMED
                if kind == "system":
                    return EvidenceClass.SYSTEM_CONFIG
        return EvidenceClass.AGENT_INFERRED


    def _admission_state(self, candidate: MemoryCandidate, evidence: EvidenceClass) -> LifecycleState:
        if evidence in {EvidenceClass.USER_STATED, EvidenceClass.TOOL_OBSERVED, EvidenceClass.TEST_PROVEN, EvidenceClass.OUTCOME_CONFIRMED, EvidenceClass.SYSTEM_CONFIG}:
            return LifecycleState.ACTIVE
        if evidence == EvidenceClass.AGENT_INFERRED:
            return LifecycleState.RAW
        if candidate.confidence < 0.7 or candidate.importance < 0.5:
            return LifecycleState.RAW
        return LifecycleState.ACTIVE


    def _stronger_evidence(self, left: EvidenceClass, right: EvidenceClass) -> EvidenceClass:
        rank = {
            EvidenceClass.AGENT_INFERRED: 0,
            EvidenceClass.SYSTEM_CONFIG: 1,
            EvidenceClass.TOOL_OBSERVED: 2,
            EvidenceClass.USER_STATED: 3,
            EvidenceClass.OUTCOME_CONFIRMED: 4,
            EvidenceClass.TEST_PROVEN: 5,
        }
        return right if rank[right] > rank[left] else left


    def _should_pin(self, candidate: MemoryCandidate, evidence: EvidenceClass) -> bool:
        if candidate.type in {MemoryType.USER_CORRECTION, MemoryType.WARNING}:
            return True
        return evidence in {EvidenceClass.SYSTEM_CONFIG} or "never" in candidate.content.lower() or "always" in candidate.content.lower()


    def _content_hash(self, scope: str, memory_type: MemoryType, content: str) -> str:
        normalized = " ".join(self._query_terms(content))
        if not normalized:
            normalized = content.strip().lower()
        payload = f"{scope}:{memory_type.value}:{normalized}"
        return sha256(payload.encode("utf-8")).hexdigest()[:16]


    def _overlap_count(self, left: str, right: str) -> int:
        return len(set(self._query_terms(left)) & set(self._query_terms(right)))


    def _memory_from_row(self, row: Any) -> MemoryRecord:
        return MemoryRecord(
            id=row["id"],
            type=MemoryType(row["type"]),
            scope=row["scope"],
            content=row["content"],
            source_event_id=row["source_event_id"],
            confidence=row["confidence"],
            importance=row["importance"],
            status=row["status"],
            metadata=loads(row["metadata_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_used_at=row["last_used_at"],
            use_count=row["use_count"],
            evidence_class=EvidenceClass(row["evidence_class"]),
            content_hash=row["content_hash"],
            pinned=bool(row["pinned"]),
            source_memory_ids=loads(row["source_memory_ids_json"]) if row["source_memory_ids_json"] else [],
            superseded_by=row["superseded_by"],
            reinforced_count=row["reinforced_count"],
            utility_score=row["utility_score"],
            last_feedback_at=row["last_feedback_at"],
            embedding_provider=row["embedding_provider"],
            embedding_model=row["embedding_model"],
            embedding_dimensions=row["embedding_dimensions"],
        )


    def _row_embedding_matches_active(self, row: Any) -> bool:
        metadata = embedder_metadata(self.embedding)
        return (
            row["embedding_provider"] == metadata["provider"]
            and row["embedding_model"] == metadata["model"]
            and row["embedding_dimensions"] == metadata["dimensions"]
        )


    def _lexical_score(self, query: str, content: str) -> float:
        query_terms = set(self._query_terms(query))
        content_terms = set(self._query_terms(content))
        if not query_terms:
            return 0.0
        return len(query_terms & content_terms) / len(query_terms)


    def _get_session(self, session_id: str) -> dict[str, Any]:
        rows = self.db.query("SELECT * FROM work_sessions WHERE id = ?", (session_id,))
        if not rows:
            raise ValueError(f"unknown work session: {session_id}")
        row = rows[0]
        return {
            "id": row["id"],
            "scope": row["scope"],
            "goal": row["goal"],
            "agent": row["agent"],
            "status": row["status"],
            "last_workspace_id": row["last_workspace_id"],
            "last_trace_id": row["last_trace_id"],
            "metadata": loads(row["metadata_json"]),
        }


    def _attach_workspace_to_session(self, session_id: str, workspace: Workspace) -> None:
        session = self._get_session(session_id)
        # Merge (not overwrite) so outcome feedback credits everything recalled
        # across the session — a later small/abstaining prepare must not wipe
        # the attribution for the packet the agent actually worked from.
        prior_memories = session["metadata"].get("last_recalled_memory_ids") or []
        prior_lessons = session["metadata"].get("last_recalled_lesson_ids") or []
        merged_memories = list(dict.fromkeys([*prior_memories, *[item.memory.id for item in workspace.memories]]))[:60]
        merged_lessons = list(dict.fromkeys([*prior_lessons, *workspace.lesson_ids]))[:24]
        metadata = session["metadata"] | {
            "last_workspace_id": workspace.id,
            "last_trace_id": workspace.trace_id,
            "last_recalled_memory_ids": merged_memories,
            "last_recalled_lesson_ids": merged_lessons,
        }
        self.db.execute(
            """
            UPDATE work_sessions
            SET last_workspace_id = ?, last_trace_id = ?, metadata_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (workspace.id, workspace.trace_id, dumps(metadata), now(), session_id),
        )


    def _apply_session_outcome_feedback(self, session_id: str, success: bool | None, tests: list[str], remaining_risk: str | None) -> None:
        if success is None:
            # No outcome signal: reinforcing recalled memories here would teach
            # the ranker from a constant, so learn nothing instead.
            return
        session = self._get_session(session_id)
        recalled = session["metadata"].get("last_recalled_memory_ids") or []
        recalled_lessons = session["metadata"].get("last_recalled_lesson_ids") or []
        if not recalled and not recalled_lessons:
            return
        signal = MemoryFeedbackSignal.HELPFUL if success and tests else MemoryFeedbackSignal.USED if success else MemoryFeedbackSignal.IGNORED
        reason = "successful task outcome" if success else f"task did not complete cleanly: {remaining_risk or 'unknown risk'}"
        for memory_id in recalled[:30]:
            self.feedback_memory(
                MemoryFeedbackRequest(
                    memory_id=memory_id,
                    scope=session["scope"],
                    signal=signal,
                    actor=session["agent"],
                    reason=reason,
                    session_id=session_id,
                    workspace_id=session.get("last_workspace_id"),
                    trace_id=session.get("last_trace_id"),
                )
            )
        for lesson_id in recalled_lessons[:12]:
            self._feedback_lesson(
                lesson_id=lesson_id,
                scope=session["scope"],
                signal=signal,
                actor=session["agent"],
                reason=reason,
                session_id=session_id,
                workspace_id=session.get("last_workspace_id"),
                trace_id=session.get("last_trace_id"),
            )


    def _feedback_lesson(
        self,
        lesson_id: str,
        scope: str,
        signal: MemoryFeedbackSignal,
        actor: str,
        reason: str,
        session_id: str | None = None,
        workspace_id: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        rows = self.db.query("SELECT * FROM lesson_cards WHERE id = ? AND scope = ?", (lesson_id, scope))
        if not rows:
            return
        delta = {
            MemoryFeedbackSignal.HELPFUL: 0.1,
            MemoryFeedbackSignal.USED: 0.05,
            MemoryFeedbackSignal.IGNORED: -0.025,
            MemoryFeedbackSignal.HARMFUL: -0.18,
        }[signal]
        timestamp = now()
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO lesson_feedback(
                  id, scope, lesson_id, session_id, workspace_id, trace_id,
                  signal, actor, reason, delta, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("lfb"),
                    scope,
                    lesson_id,
                    session_id,
                    workspace_id,
                    trace_id,
                    signal.value,
                    actor,
                    reason,
                    delta,
                    timestamp,
                ),
            )
            self.db.execute(
                """
                UPDATE lesson_cards
                SET utility_score = MAX(-1.0, MIN(1.0, utility_score + ?)),
                    last_feedback_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (delta, timestamp, timestamp, lesson_id),
            )


    def _format_work_event(self, event: WorkEventRequest) -> str:
        parts = [f"{event.kind.value}: {event.content}"]
        if event.files:
            parts.append(f"files: {', '.join(event.files)}")
        if event.symbols:
            parts.append(f"symbols: {', '.join(event.symbols)}")
        if event.commands:
            parts.append(f"commands: {' | '.join(event.commands)}")
        if event.tests:
            parts.append(f"tests: {', '.join(event.tests)}")
        return "\n".join(parts)


    def _engineering_goal(self, goal: str, files: list[str], symbols: list[str]) -> str:
        suffix = []
        if files:
            suffix.append(f"Files: {', '.join(files)}")
        if symbols:
            suffix.append(f"Symbols: {', '.join(symbols)}")
        if suffix:
            return f"{goal}\n" + "\n".join(suffix)
        return goal


    def _link_engineering_memories(self, memories: list[MemoryRecord]) -> None:
        files = [memory for memory in memories if memory.type == MemoryType.FILE]
        tests = [memory for memory in memories if memory.type == MemoryType.TEST]
        errors = [memory for memory in memories if memory.type in {MemoryType.ERROR, MemoryType.WARNING}]
        fixes = [memory for memory in memories if memory.type == MemoryType.FIX]
        rejected = [memory for memory in memories if memory.type == MemoryType.REJECTED_APPROACH]
        decisions = [memory for memory in memories if memory.type == MemoryType.DECISION]

        for memory in memories:
            for file_memory in files:
                if memory.id != file_memory.id:
                    self._insert_link(memory.id, file_memory.id, LinkType.TOUCHES_FILE, 0.85, {"worker": "engineering"})
            for test_memory in tests:
                if memory.id != test_memory.id and memory.type in {MemoryType.ERROR, MemoryType.FIX, MemoryType.WARNING}:
                    self._insert_link(memory.id, test_memory.id, LinkType.TESTED_BY, 0.82, {"worker": "engineering"})
        for error in errors:
            for fix in fixes:
                self._insert_link(error.id, fix.id, LinkType.FIXED_BY, 0.9, {"worker": "engineering"})
            for reject in rejected:
                self._insert_link(reject.id, error.id, LinkType.REJECTED_FOR, 0.88, {"worker": "engineering"})
        for decision in decisions:
            for memory in memories:
                if memory.id != decision.id:
                    self._insert_link(memory.id, decision.id, LinkType.DECIDED_BY, 0.7, {"worker": "engineering"})


    def _update_wiki(self, scope: str) -> None:
        memories = self.list_memories(scope)
        pages = {
            "index.md": self._wiki_index(scope, memories),
            "decisions.md": self._wiki_for_types("Decisions", memories, {MemoryType.DECISION}),
            "failures.md": self._wiki_for_types("Failures", memories, {MemoryType.ERROR, MemoryType.REJECTED_APPROACH, MemoryType.WARNING}),
            "procedures.md": self._wiki_for_types("Procedures", memories, {MemoryType.SKILL, MemoryType.FIX, MemoryType.COMMAND}),
            "open-loops.md": self._wiki_for_types("Open Loops", memories, {MemoryType.OPEN_LOOP}),
            "error-book.md": self._wiki_for_types("Error Book", memories, {MemoryType.ERROR, MemoryType.WARNING, MemoryType.REJECTED_APPROACH, MemoryType.USER_CORRECTION}),
            "timeline.md": self._wiki_timeline(memories),
        }
        for page, content in pages.items():
            source_ids = re.findall(r"`(mem_[a-f0-9]+)`", content)
            self.db.execute(
                """
                INSERT INTO wiki_pages(id, scope, page, content, source_memory_ids_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope, page) DO UPDATE SET
                  content = excluded.content,
                  source_memory_ids_json = excluded.source_memory_ids_json,
                  updated_at = excluded.updated_at
                """,
                (new_id("wik"), scope, page, content, dumps(source_ids), now()),
            )


    def _wiki_index(self, scope: str, memories: list[MemoryRecord]) -> str:
        counts: dict[str, int] = defaultdict(int)
        for memory in memories:
            counts[memory.type.value] += 1
        rows = "\n".join(f"- {memory_type}: {count}" for memory_type, count in sorted(counts.items()))
        return f"# Engram Wiki: {scope}\n\n## Memory Counts\n{rows or '- none'}\n\n## Pages\n- decisions.md\n- failures.md\n- procedures.md\n- open-loops.md\n- error-book.md\n- timeline.md\n"


    def _wiki_for_types(self, title: str, memories: list[MemoryRecord], types: set[MemoryType]) -> str:
        lines = [f"# {title}"]
        for memory in memories:
            if memory.type in types:
                lines.append(f"- `{memory.id}` [{memory.type.value} confidence={memory.confidence:.2f}] {memory.content}")
        if len(lines) == 1:
            lines.append("- none")
        return "\n".join(lines) + "\n"


    def _wiki_timeline(self, memories: list[MemoryRecord]) -> str:
        lines = ["# Timeline"]
        for memory in sorted(memories, key=lambda item: item.created_at):
            lines.append(f"- {memory.created_at} `{memory.id}` [{memory.type.value}] {memory.content}")
        if len(lines) == 1:
            lines.append("- none")
        return "\n".join(lines) + "\n"


    def _query_terms(self, text: str) -> list[str]:
        stop = {"the", "and", "for", "with", "that", "this", "what", "how", "should", "from"}
        return [term for term in re.findall(r"[a-zA-Z0-9_]+", text.lower()) if len(term) > 2 and term not in stop]


    def _type_boost(self, memory_type: MemoryType) -> float:
        return {
            MemoryType.OPEN_LOOP: 0.08,
            MemoryType.WARNING: 0.12,
            MemoryType.USER_CORRECTION: 0.11,
            MemoryType.REJECTED_APPROACH: 0.1,
            MemoryType.DECISION: 0.07,
            MemoryType.FIX: 0.06,
            MemoryType.TEST: 0.05,
            MemoryType.FILE: 0.04,
            MemoryType.COMMAND: 0.04,
            MemoryType.PREFERENCE: 0.06,
            MemoryType.SKILL: 0.05,
            MemoryType.ERROR: 0.04,
        }.get(memory_type, 0.0)


    def _parse_time(self, value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None


    def _decay_factor(
        self,
        created_at: str,
        updated_at: str,
        last_used_at: str | None = None,
        last_feedback_at: str | None = None,
        reinforced: bool = False,
        pinned: bool = False,
    ) -> float:
        if pinned:
            return 1.0
        anchor = self._parse_time(last_feedback_at) or self._parse_time(last_used_at) or self._parse_time(updated_at) or self._parse_time(created_at)
        if anchor is None:
            return 1.0
        age_days = max(0.0, (datetime.now(UTC) - anchor).total_seconds() / 86400)
        half_life = 180.0 if reinforced else 90.0
        return max(0.15, min(1.0, 0.5 ** (age_days / half_life)))


    def _evidence_boost(self, evidence: EvidenceClass) -> float:
        return {
            EvidenceClass.OUTCOME_CONFIRMED: 0.06,
            EvidenceClass.TEST_PROVEN: 0.055,
            EvidenceClass.USER_STATED: 0.045,
            EvidenceClass.SYSTEM_CONFIG: 0.04,
            EvidenceClass.TOOL_OBSERVED: 0.025,
            EvidenceClass.AGENT_INFERRED: -0.02,
        }.get(evidence, 0.0)


    def _link_boost(self, link_type: str) -> float:
        return {
            LinkType.UPDATES.value: 0.22,
            LinkType.CONTRADICTS.value: 0.2,
            LinkType.DEPENDS_ON.value: 0.18,
            LinkType.CAUSED_BY.value: 0.16,
            LinkType.SUPPORTS.value: 0.14,
            LinkType.MENTIONS.value: 0.11,
            LinkType.SAME_ENTITY.value: 0.1,
            LinkType.SIMILAR_TO.value: 0.08,
            LinkType.FAILED_BECAUSE.value: 0.22,
            LinkType.FIXED_BY.value: 0.22,
            LinkType.TESTED_BY.value: 0.2,
            LinkType.TOUCHES_FILE.value: 0.18,
            LinkType.REJECTED_FOR.value: 0.2,
            LinkType.DECIDED_BY.value: 0.16,
            LinkType.SUPERSEDES.value: 0.24,
        }.get(link_type, 0.05)


    def _estimate_tokens(self, text: str) -> int:
        return max(1, len(text) // 4)


    def _fingerprint(self, content: str) -> str:
        terms = sorted(set(self._query_terms(content)))
        return " ".join(terms[:12])
