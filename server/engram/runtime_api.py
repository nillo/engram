from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from .common import ENGRAM_BLOCK_END, ENGRAM_BLOCK_START, new_id, now, redact_secrets
from .context import ContextService
from .db import Database, dumps, loads
from .embedding import cosine
from .models import (
    CommitRequest,
    BenchmarkRun,
    BenchmarkRunRequest,
    EventKind,
    EvidenceClass,
    EvalMetric,
    EvalRun,
    EvalRunRequest,
    FragilityItem,
    FragilityReport,
    FragilityRequest,
    LinkType,
    LifecycleState,
    LessonCard,
    LessonPack,
    LessonPackExportRequest,
    LessonPackImportRequest,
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
    OnboardingPacket,
    OnboardingRequest,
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
)
from .project import project_metadata


class RuntimeApiService(ContextService):
    def observe(self, event: ObservedEvent) -> ObserveResponse:
        with self.db.transaction():
            content = redact_secrets(event.content)
            metadata = self._with_project_metadata(event.metadata)
            event_id = self._insert_event(event.scope, event.kind, event.actor, content, metadata)
            sensory = self.sensory_worker.analyze(content)
            candidates = self.extraction_worker.extract(content, sensory)
            for candidate in candidates:
                candidate.metadata.setdefault("project", metadata["project"])
            memories = [self._insert_memory(candidate, event.scope, event_id) for candidate in candidates]
            self._schedule_link_new_memories(memories, event.scope)
            return ObserveResponse(event_id=event_id, memories=memories)


    def think(self, request: ThinkRequest) -> Workspace:
        self.drain_link_tasks()
        intent = request.intent or self._classify_intent(request.task_state)
        seeds = self._seed_candidates(request.goal, request.scope, intent)
        expanded = self._expand_graph(seeds, request.scope)
        # Exclusions filter after expansion too: the graph walk can re-surface
        # an excluded memory through a non-excluded neighbour.
        for memory_id in request.excluded_memory_ids:
            expanded.pop(memory_id, None)
        if request.min_score is not None:
            expanded = {memory_id: candidate for memory_id, candidate in expanded.items() if candidate.score >= request.min_score}
        ranked = sorted(expanded.values(), key=lambda item: item.score, reverse=True)
        packet, selected, packet_lessons = self._compile_workspace(request, ranked, intent)
        context_stats = self.context_meter.stats(
            packet,
            budget_tokens=request.budget_tokens,
            provider_profile=request.provider_profile,
            selected_memory_count=len(selected),
            candidate_count=len(ranked),
            baseline_text=request.baseline_text,
            baseline_tokens=request.baseline_tokens,
            selected_lesson_count=len(packet_lessons),
        )
        trace_id = new_id("trc")
        workspace_id = new_id("wrk")
        created_at = now()
        trace = {
            "goal": request.goal,
            "task_state": request.task_state,
            "intent": intent.value,
            "candidate_count": len(ranked),
            "selected_ids": [item.memory.id for item in selected],
            # The lessons actually printed into the packet — not a separate,
            # wider selection — so traces and feedback reflect what the agent saw.
            "lesson_ids": [lesson.id for lesson in packet_lessons],
            "context_stats": context_stats.model_dump(mode="json"),
            "candidates": [
                {"id": item.memory.id, "score": item.score, "reasons": item.reasons}
                for item in ranked[:50]
            ],
        }
        self.db.execute(
            """
            INSERT INTO recall_traces(id, scope, goal, budget_tokens, packet, trace_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (trace_id, request.scope, request.goal, request.budget_tokens, packet, dumps(trace), created_at),
        )
        self.db.execute(
            """
            INSERT INTO workspaces(id, trace_id, scope, goal, budget_tokens, packet, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (workspace_id, trace_id, request.scope, request.goal, request.budget_tokens, packet, created_at),
        )
        self._mark_used([item.memory.id for item in selected])
        return Workspace(
            id=workspace_id,
            scope=request.scope,
            goal=request.goal,
            budget_tokens=request.budget_tokens,
            context_packet=packet,
            memories=selected,
            trace_id=trace_id,
            context_stats=context_stats if request.show_context_stats else None,
            lesson_ids=[lesson.id for lesson in packet_lessons],
        )


    def commit(self, request: CommitRequest) -> ObserveResponse:
        status = "succeeded" if request.success else "failed"
        content = f"Outcome for goal '{request.goal}' {status}: {request.outcome}"
        return self.observe(
            ObservedEvent(
                content=content,
                scope=request.scope,
                kind="outcome",
                actor="mem",
                metadata={"goal": request.goal, "success": request.success, **request.metadata},
            )
        )


    def sleep(self, request: SleepRequest) -> SleepResponse:
        with self._sleep_lock, self.db.runtime_lock(f"sleep:{request.scope}"), self.db.transaction():
            locked = self.db.execute(
                """
                INSERT INTO setup_checks(id, agent, dry_run, plan_json, created_at)
                VALUES (?, ?, 1, ?, ?)
                """,
                (new_id("slp"), f"sleep:{request.scope}", dumps({"scope": request.scope, "lock": True}), now()),
            )
            rows = self.db.query(
                "SELECT * FROM memories WHERE scope = ? AND status IN ('active', 'reinforced', 'raw') ORDER BY created_at",
                (request.scope,),
            )
            by_fingerprint: dict[tuple[str, str], list[MemoryRecord]] = defaultdict(list)
            for row in rows:
                memory = self._memory_from_row(row)
                fingerprint = memory.content_hash or self._content_hash(memory.scope, memory.type, memory.content)
                by_fingerprint[(memory.type.value, fingerprint)].append(memory)

            archived = 0
            promoted = 0
            reinforced = 0
            raw_archived = 0
            links = 0
            for group in by_fingerprint.values():
                if len(group) < 2:
                    continue
                keeper = max(group, key=lambda m: (m.pinned, m.use_count, m.utility_score, m.importance, m.confidence, m.created_at))
                for duplicate in group:
                    if duplicate.id == keeper.id or duplicate.status == LifecycleState.ARCHIVED.value:
                        continue
                    self._transition_memory(
                        duplicate,
                        LifecycleState.ARCHIVED,
                        actor="sleep",
                        reason=f"duplicate of {keeper.id}",
                        superseded_by=keeper.id,
                    )
                    archived += 1
                    links += self._insert_link(keeper.id, duplicate.id, LinkType.SAME_ENTITY, 0.9, {"sleep": True})
                if keeper.status == LifecycleState.ACTIVE.value:
                    self._reinforce_memory(keeper, actor="sleep", reason="duplicate group keeper")
                    reinforced += 1

                if keeper.type in {MemoryType.EPISODE, MemoryType.ERROR} and len(group) >= 3:
                    promoted_memory = self._insert_memory(
                        MemoryCandidate(
                            type=MemoryType.FACT if keeper.type == MemoryType.EPISODE else MemoryType.SKILL,
                            content=f"Repeated experience: {keeper.content}",
                            confidence=min(0.95, keeper.confidence + 0.1),
                            importance=min(1.0, keeper.importance + 0.15),
                            metadata={"promoted_from": [m.id for m in group]},
                        ),
                        request.scope,
                        keeper.source_event_id,
                    )
                    promoted += 1
                    links += self._insert_link(promoted_memory.id, keeper.id, LinkType.SUPPORTS, 0.8, {"sleep": True})

            raw_archived += self._archive_stale_raw(request.scope, request.aggressive)
            weak_archived = self._archive_low_utility(request.scope, request.aggressive)
            self._update_wiki(request.scope)
            return SleepResponse(
                scope=request.scope,
                duplicates_archived=archived,
                links_created=links,
                promoted_memories=promoted,
                raw_archived=raw_archived + weak_archived,
                reinforced_memories=reinforced,
            )


    def start_work(self, request: WorkStartRequest) -> WorkStartResponse:
        session_id = new_id("ses")
        timestamp = now()
        self.db.execute(
            """
            INSERT INTO work_sessions(id, scope, goal, agent, status, metadata_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'active', ?, ?, ?)
            """,
            (session_id, request.scope, request.goal, request.agent, dumps(request.metadata), timestamp, timestamp),
        )
        event = self.record_work_event(
            WorkEventRequest(
                session_id=session_id,
                kind=WorkEventKind.TASK_STARTED,
                content=request.goal,
                metadata={"agent": request.agent, **request.metadata},
            )
        )
        return WorkStartResponse(session_id=session_id, event_id=event.event_id)


    def record_work_event(self, request: WorkEventRequest) -> WorkEventResponse:
        # Redact secrets on EVERY ingestion path (hook auto-capture AND the
        # deliberate engram_record/MCP path) so a pasted credential never reaches
        # work_events or minted memories — not just the events row via observe().
        request = request.model_copy(
            update={
                "content": redact_secrets(request.content),
                "commands": [redact_secrets(command) for command in request.commands],
            }
        )
        with self.db.transaction():
            session = self._get_session(request.session_id)
            # Hook auto-capture is a high-volume firehose; the deliberate
            # engram_record path (no hook_event) stays on the full extractor.
            hook_origin = bool(request.metadata.get("hook_event"))
            event_content = self._format_work_event(request)
            event_metadata = {
                "work_session_id": request.session_id,
                "work_kind": request.kind.value,
                "files": request.files,
                "symbols": request.symbols,
                "commands": request.commands,
                "tests": request.tests,
                **request.metadata,
            }
            if request.kind == WorkEventKind.NOTE:
                event_id = self._insert_event(
                    session["scope"],
                    EventKind.ASSISTANT,
                    session["agent"],
                    event_content,
                    event_metadata,
                )
                observed_memories: list[MemoryRecord] = []
            elif hook_origin:
                # Skip the generic NLP extractor (per-capitalized-token ENTITY
                # spam over tool dumps); keep only curated engineering candidates.
                event_id = self._insert_event(
                    session["scope"],
                    EventKind.TOOL,
                    session["agent"],
                    event_content,
                    event_metadata,
                )
                observed_memories = []
            else:
                observe = self.observe(
                    ObservedEvent(
                        content=event_content,
                        scope=session["scope"],
                        kind=EventKind.TOOL,
                        actor=session["agent"],
                        metadata=event_metadata,
                    )
                )
                event_id = observe.event_id
                observed_memories = observe.memories
            work_event_id = new_id("wev")
            self.db.execute(
                """
                INSERT INTO work_events(
                  id, session_id, event_id, kind, content, files_json, symbols_json,
                  commands_json, tests_json, metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    work_event_id,
                    request.session_id,
                    event_id,
                    request.kind.value,
                    request.content,
                    dumps(request.files),
                    dumps(request.symbols),
                    dumps(request.commands),
                    dumps(request.tests),
                    dumps(request.metadata),
                    now(),
                ),
            )
            candidates = self.engineering_worker.extract(
                request.kind,
                request.content,
                request.files,
                request.symbols,
                request.commands,
                request.tests,
            )
            if hook_origin:
                # Drop the per-event firehose types from auto-capture: the
                # generic EPISODE, re-derivable FILE pointers (still kept on the
                # work_events row), and ENTITY noise. High-signal kinds
                # (errors/warnings/decisions/tests/commands/corrections) remain.
                candidates = [
                    candidate
                    for candidate in candidates
                    if candidate.type not in {MemoryType.EPISODE, MemoryType.FILE, MemoryType.ENTITY}
                ]
            for candidate in candidates:
                candidate.metadata["_engram_trusted_evidence"] = True
            if request.kind == WorkEventKind.NOTE:
                memories = [
                    self._insert_memory(
                        candidate,
                        session["scope"],
                        event_id,
                        forced_evidence=EvidenceClass.AGENT_INFERRED,
                        forced_status=LifecycleState.RAW,
                        inbox_reason="agent note requires review",
                    )
                    for candidate in candidates
                ]
            else:
                memories = [self._insert_memory(candidate, session["scope"], event_id) for candidate in candidates]
            self._schedule_link_new_memories(memories, session["scope"])
            self._link_engineering_memories(memories)
            self._update_lesson_cards(session["scope"], request.kind, request, memories)
            self.db.execute("UPDATE work_sessions SET updated_at = ? WHERE id = ?", (now(), request.session_id))
            return WorkEventResponse(work_event_id=work_event_id, event_id=event_id, memories=observed_memories + memories)


    def prepare_work(self, request: WorkPrepareRequest) -> WorkContext:
        task_state = {"files": request.files, "symbols": request.symbols, "mode": "engineering_work"}
        goal = self._engineering_goal(request.goal, request.files, request.symbols)
        workspace = self.think(
            ThinkRequest(
                goal=goal,
                scope=request.scope,
                budget_tokens=request.budget_tokens,
                task_state=task_state,
                intent=request.intent,
                provider_profile=request.provider_profile,
                baseline_text=request.baseline_text,
                baseline_tokens=request.baseline_tokens,
                show_context_stats=request.show_context_stats,
                packet_style=request.packet_style,
                excluded_memory_ids=request.excluded_memory_ids,
                excluded_lesson_ids=request.excluded_lesson_ids,
                min_score=request.min_score,
                min_lesson_score=request.min_lesson_score,
            )
        )
        if request.session_id:
            self._attach_workspace_to_session(request.session_id, workspace)
        warnings = [
            item.memory
            for item in workspace.memories
            if item.memory.type in {MemoryType.WARNING, MemoryType.ERROR, MemoryType.REJECTED_APPROACH, MemoryType.USER_CORRECTION}
        ]
        error_book = self.error_book(request.scope)
        return WorkContext(workspace=workspace, warnings=warnings, error_book=error_book[:10])


    def finish_work(self, request: WorkFinishRequest) -> WorkEventResponse:
        session = self._get_session(request.session_id)
        content = request.outcome
        if request.remaining_risk:
            content = f"{content}\nRemaining risk: {request.remaining_risk}"
        response = self.record_work_event(
            WorkEventRequest(
                session_id=request.session_id,
                kind=WorkEventKind.TASK_COMPLETED,
                content=content,
                files=request.files,
                tests=request.tests,
                metadata={"success": request.success, **request.metadata},
            )
        )
        self._apply_session_outcome_feedback(request.session_id, request.success, request.tests, request.remaining_risk)
        # Tri-state: None means the session ended without an outcome signal
        # (hook-driven stop with no test evidence) — neither completed nor failed.
        if request.success is True:
            session_status = "completed"
        elif request.success is False:
            session_status = "failed"
        else:
            session_status = "stopped"
        self.db.execute(
            "UPDATE work_sessions SET status = ?, updated_at = ? WHERE id = ?",
            (session_status, now(), request.session_id),
        )
        if request.success is False:
            self.record_work_event(
                WorkEventRequest(
                    session_id=request.session_id,
                    kind=WorkEventKind.TEST_FAILED,
                    content=f"Task failed: {request.outcome}",
                    files=request.files,
                    tests=request.tests,
                    metadata={"remaining_risk": request.remaining_risk, "scope": session["scope"]},
                )
            )
        return response


    def feedback_memory(self, request: MemoryFeedbackRequest) -> MemoryFeedbackRecord:
        memory = self.get_memory(request.memory_id)
        if memory is None:
            raise ValueError(f"unknown memory: {request.memory_id}")
        signal_delta = {
            MemoryFeedbackSignal.HELPFUL: 0.08,
            MemoryFeedbackSignal.USED: 0.04,
            MemoryFeedbackSignal.IGNORED: -0.02,
            MemoryFeedbackSignal.HARMFUL: -0.14,
        }
        delta = signal_delta[request.signal]
        feedback_id = new_id("fbk")
        timestamp = now()
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO memory_feedback(
                  id, scope, memory_id, session_id, workspace_id, trace_id, signal,
                  actor, reason, delta, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    feedback_id,
                    request.scope,
                    request.memory_id,
                    request.session_id,
                    request.workspace_id,
                    request.trace_id,
                    request.signal.value,
                    request.actor,
                    request.reason,
                    delta,
                    timestamp,
                ),
            )
            before = memory.model_dump(mode="json")
            self.db.execute(
                """
                UPDATE memories
                SET utility_score = MAX(-1.0, MIN(1.0, utility_score + ?)),
                    importance = MAX(0.05, MIN(1.0, importance + (? * 0.25))),
                    last_feedback_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (delta, delta, timestamp, timestamp, request.memory_id),
            )
            updated = self.get_memory(request.memory_id) or memory
            self._record_mutation(
                request.memory_id,
                f"feedback:{request.signal.value}",
                request.actor,
                request.reason or "memory feedback",
                before,
                updated.model_dump(mode="json"),
            )
        return MemoryFeedbackRecord(
            id=feedback_id,
            scope=request.scope,
            memory_id=request.memory_id,
            session_id=request.session_id,
            workspace_id=request.workspace_id,
            trace_id=request.trace_id,
            signal=request.signal,
            actor=request.actor,
            reason=request.reason,
            delta=delta,
            created_at=timestamp,
        )


    def error_book(self, scope: str = "global", mode: str = "flat") -> list[MemoryRecord] | list[dict[str, Any]]:
        rows = self.db.query(
            """
            SELECT * FROM memories
            WHERE scope = ? AND status IN ('active', 'reinforced')
              AND type IN ('error', 'warning', 'rejected_approach', 'user_correction')
            ORDER BY importance DESC, created_at DESC
            """,
            (scope,),
        )
        memories = [self._memory_from_row(row) for row in rows]
        if mode == "structured":
            return [self._structured_error_entry(memory) for memory in memories]
        return memories


    def list_wiki_pages(self, scope: str = "global") -> list[str]:
        rows = self.db.query("SELECT page FROM wiki_pages WHERE scope = ? ORDER BY page", (scope,))
        return [row["page"] for row in rows]


    def get_wiki_page(self, scope: str, page: str) -> dict[str, Any] | None:
        rows = self.db.query("SELECT * FROM wiki_pages WHERE scope = ? AND page = ?", (scope, page))
        if not rows:
            return None
        row = rows[0]
        return {
            "scope": row["scope"],
            "page": row["page"],
            "content": row["content"],
            "source_memory_ids": loads(row["source_memory_ids_json"]),
            "updated_at": row["updated_at"],
        }


    def list_memories(self, scope: str = "global", memory_type: str | None = None, status: str = "active") -> list[MemoryRecord]:
        params: list[Any] = [scope]
        if status == "active":
            where = "scope = ? AND status IN ('active', 'reinforced')"
        elif status == "all":
            where = "scope = ?"
        else:
            where = "scope = ? AND status = ?"
            params.append(status)
        if memory_type:
            where += " AND type = ?"
            params.append(memory_type)
        rows = self.db.query(f"SELECT * FROM memories WHERE {where} ORDER BY importance DESC, created_at DESC", tuple(params))
        return [self._memory_from_row(row) for row in rows]


    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        rows = self.db.query("SELECT * FROM memories WHERE id = ?", (memory_id,))
        return self._memory_from_row(rows[0]) if rows else None


    def update_memory(self, memory_id: str, request: MemoryUpdateRequest) -> MemoryRecord:
        memory = self.get_memory(memory_id)
        if memory is None:
            raise ValueError(f"unknown memory: {memory_id}")
        if request.action == MemoryMutationAction.PIN:
            self._set_memory_fields(memory, {"pinned": 1}, request.actor, request.reason or "pinned", request.action.value)
        elif request.action == MemoryMutationAction.UNPIN:
            self._set_memory_fields(memory, {"pinned": 0}, request.actor, request.reason or "unpinned", request.action.value)
        elif request.action == MemoryMutationAction.ARCHIVE:
            self._transition_memory(memory, LifecycleState.ARCHIVED, request.actor, request.reason or "manual archive")
        elif request.action == MemoryMutationAction.REINFORCE:
            self._reinforce_memory(memory, request.actor, request.reason or "manual reinforce")
        elif request.action in {MemoryMutationAction.SUPERSEDE, MemoryMutationAction.CONTRADICT}:
            if not request.target_memory_id:
                raise ValueError("target_memory_id is required")
            state = LifecycleState.SUPERSEDED if request.action == MemoryMutationAction.SUPERSEDE else LifecycleState.CONTRADICTED
            self._transition_memory(memory, state, request.actor, request.reason or request.action.value, superseded_by=request.target_memory_id)
        return self.get_memory(memory_id) or memory


    def audit(self, scope: str | None = None, memory_id: str | None = None) -> list[MemoryMutationRecord]:
        params: list[Any] = []
        where = []
        join = ""
        if scope:
            join = "JOIN memories m ON m.id = mm.memory_id"
            where.append("m.scope = ?")
            params.append(scope)
        if memory_id:
            where.append("mm.memory_id = ?")
            params.append(memory_id)
        clause = "WHERE " + " AND ".join(where) if where else ""
        rows = self.db.query(
            f"""
            SELECT mm.* FROM memory_mutations mm
            {join}
            {clause}
            ORDER BY mm.created_at DESC
            LIMIT 200
            """,
            tuple(params),
        )
        return [self._mutation_from_row(row) for row in rows]


    def list_lessons(self, scope: str = "global", status: str = "active") -> list[LessonCard]:
        rows = self.db.query(
            "SELECT * FROM lesson_cards WHERE scope = ? AND status = ? ORDER BY utility_score DESC, hit_count DESC, updated_at DESC",
            (scope, status),
        )
        return [self._lesson_from_row(row) for row in rows]


    def get_lesson(self, lesson_id: str) -> LessonCard | None:
        rows = self.db.query("SELECT * FROM lesson_cards WHERE id = ?", (lesson_id,))
        return self._lesson_from_row(rows[0]) if rows else None


    def list_inbox(self, scope: str = "global", status: str = "pending") -> list[MemoryReviewItem]:
        rows = self.db.query(
            "SELECT * FROM memory_inbox WHERE scope = ? AND status = ? ORDER BY created_at DESC",
            (scope, status),
        )
        return [self._review_from_row(row) for row in rows]


    def update_inbox(self, review_id: str, request: MemoryReviewUpdateRequest) -> MemoryReviewItem:
        rows = self.db.query("SELECT * FROM memory_inbox WHERE id = ?", (review_id,))
        if not rows:
            raise ValueError(f"unknown inbox item: {review_id}")
        item = self._review_from_row(rows[0])
        memory = self.get_memory(item.memory_id)
        if memory is None:
            raise ValueError(f"unknown inbox memory: {item.memory_id}")
        if request.action == MemoryReviewAction.APPROVE:
            self._transition_memory(memory, LifecycleState.ACTIVE, request.actor, request.reason or "inbox approved")
            status = "approved"
        elif request.action == MemoryReviewAction.REJECT:
            self._transition_memory(memory, LifecycleState.ARCHIVED, request.actor, request.reason or "inbox rejected")
            status = "rejected"
        else:
            self._transition_memory(memory, LifecycleState.ARCHIVED, request.actor, request.reason or "inbox archived")
            status = "archived"
        self.db.execute(
            "UPDATE memory_inbox SET status = ?, updated_at = ? WHERE id = ?",
            (status, now(), review_id),
        )
        updated = self.db.query("SELECT * FROM memory_inbox WHERE id = ?", (review_id,))[0]
        return self._review_from_row(updated)


    def onboarding_packet(self, request: OnboardingRequest) -> OnboardingPacket | dict[str, Any]:
        lessons = self.list_lessons(request.scope)[: request.limit]
        failures = [
            memory
            for memory in self.error_book(request.scope)
            if memory.type in {MemoryType.ERROR, MemoryType.WARNING, MemoryType.USER_CORRECTION}
        ][: request.limit]
        packet = OnboardingPacket(
            scope=request.scope,
            lessons=lessons,
            recurring_failures=failures,
            fragile_files=self.fragility_report(FragilityRequest(scope=request.scope, limit=request.limit)).items,
            useful_commands=self._top_artifact_values(request.scope, "commands_json", "command", request.limit),
            useful_tests=self._top_artifact_values(request.scope, "tests_json", "test", request.limit),
            open_loops=self.list_memories(request.scope, memory_type=MemoryType.OPEN_LOOP.value)[: request.limit],
            rejected_approaches=self.list_memories(request.scope, memory_type=MemoryType.REJECTED_APPROACH.value)[: request.limit],
        )
        if request.format == "markdown":
            return {"scope": request.scope, "format": "markdown", "content": self._onboarding_markdown(packet)}
        return packet


    def fragility_report(self, request: FragilityRequest) -> FragilityReport:
        items: dict[str, FragilityItem] = {}

        def item_for(path: str) -> FragilityItem:
            if path not in items:
                items[path] = FragilityItem(file=path, score=0.0)
            return items[path]

        for lesson in self.list_lessons(request.scope):
            for path in lesson.files:
                if request.file and path != request.file:
                    continue
                item = item_for(path)
                item.score += 5 + min(3, lesson.hit_count) + max(0.0, lesson.utility_score)
                item.lessons.append(lesson.id)
                if lesson.failure:
                    item.failures.append(lesson.failure)
                item.tests.extend(test for test in lesson.proof_tests if test not in item.tests)
                item.last_seen_at = max(filter(None, [item.last_seen_at, lesson.updated_at]), default=lesson.updated_at)

        for memory in self.list_memories(request.scope, status="active"):
            paths = set(memory.metadata.get("files", []) or [])
            if memory.type == MemoryType.FILE:
                paths.add(memory.content)
                if memory.metadata.get("path"):
                    paths.add(str(memory.metadata["path"]))
            for path in paths:
                if request.file and path != request.file:
                    continue
                item = item_for(path)
                item.memories.append(memory.id)
                item.last_seen_at = max(filter(None, [item.last_seen_at, memory.updated_at]), default=memory.updated_at)
                if memory.type in {MemoryType.ERROR, MemoryType.WARNING, MemoryType.USER_CORRECTION}:
                    item.score += 3 + max(0.0, memory.utility_score)
                    item.failures.append(memory.content)
                elif memory.type == MemoryType.REJECTED_APPROACH:
                    item.score += 2
                elif memory.type == MemoryType.FIX:
                    item.score += 1
                else:
                    item.score += 0.25
                item.tests.extend(test for test in (memory.metadata.get("tests", []) or []) if test not in item.tests)

        rows = self.db.query(
            "SELECT we.* FROM work_events we JOIN work_sessions ws ON ws.id = we.session_id WHERE ws.scope = ?",
            (request.scope,),
        )
        for row in rows:
            for path in loads(row["files_json"]):
                if request.file and path != request.file:
                    continue
                item = item_for(path)
                if row["kind"] == WorkEventKind.TEST_FAILED.value:
                    item.score += 4
                    item.failures.append(row["content"])
                elif row["kind"] == WorkEventKind.TEST_PASSED.value:
                    item.score += 0.5
                item.last_seen_at = max(filter(None, [item.last_seen_at, row["created_at"]]), default=row["created_at"])
                item.tests.extend(test for test in loads(row["tests_json"]) if test not in item.tests)

        ordered = sorted(items.values(), key=lambda item: (item.score, item.last_seen_at or ""), reverse=True)[: request.limit]
        for item in ordered:
            item.memories = sorted(set(item.memories))
            item.lessons = sorted(set(item.lessons))
            item.failures = item.failures[:5]
            item.tests = sorted(set(item.tests))[:8]
            item.score = round(item.score, 3)
        return FragilityReport(scope=request.scope, file=request.file, items=ordered)


    def export_lesson_pack(self, request: LessonPackExportRequest) -> LessonPack:
        pack = LessonPack(source_scope=request.scope, created_at=now(), lessons=self.list_lessons(request.scope))
        if request.output:
            Path(request.output).write_text(pack.model_dump_json(indent=2), encoding="utf-8")
        return pack


    def import_lesson_pack(self, request: LessonPackImportRequest) -> LessonPackImportResult:
        pack = LessonPack(**json.loads(Path(request.path).read_text(encoding="utf-8")))
        if pack.schema_version != 1:
            raise ValueError(f"unsupported lesson pack schema_version: {pack.schema_version}")
        status = "active" if request.trusted else "raw"
        imported: list[str] = []
        timestamp = now()
        with self.db.transaction():
            self._insert_event(
                request.scope,
                EventKind.SYSTEM,
                "engram",
                f"Importing {len(pack.lessons)} lessons from {pack.source_scope}",
                {"source_scope": pack.source_scope, "trusted": request.trusted, "lesson_pack": True},
            )
            for lesson in pack.lessons:
                lesson_id = new_id("les")
                self.db.execute(
                    """
                    INSERT INTO lesson_cards(
                      id, scope, failure, trigger, wrong_approach, cause, fix,
                      proof_tests_json, warning, files_json, commands_json,
                      source_memory_ids_json, hit_count, status, created_at, updated_at,
                      last_used_at, utility_score, last_feedback_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, NULL, ?, NULL)
                    ON CONFLICT(scope, failure) DO UPDATE SET
                      trigger = excluded.trigger,
                      wrong_approach = excluded.wrong_approach,
                      cause = excluded.cause,
                      fix = excluded.fix,
                      proof_tests_json = excluded.proof_tests_json,
                      warning = excluded.warning,
                      files_json = excluded.files_json,
                      commands_json = excluded.commands_json,
                      status = excluded.status,
                      utility_score = excluded.utility_score,
                      updated_at = excluded.updated_at
                    """,
                    (
                        lesson_id,
                        request.scope,
                        lesson.failure,
                        lesson.trigger,
                        lesson.wrong_approach,
                        lesson.cause,
                        lesson.fix,
                        dumps(lesson.proof_tests),
                        lesson.warning,
                        dumps(lesson.files),
                        dumps(lesson.commands),
                        dumps([]),
                        status,
                        timestamp,
                        timestamp,
                        lesson.utility_score if request.trusted else 0.0,
                    ),
                )
                row = self.db.query("SELECT id FROM lesson_cards WHERE scope = ? AND failure = ?", (request.scope, lesson.failure))[0]
                imported.append(row["id"])
            self._insert_event(
                request.scope,
                EventKind.SYSTEM,
                "engram",
                f"Lesson pack import completed: {len(imported)} lessons",
                {"lesson_ids": imported, "status": status},
            )
        return LessonPackImportResult(scope=request.scope, imported=len(imported), status=status, lesson_ids=imported)


    def _top_artifact_values(self, scope: str, column: str, memory_metadata_key: str, limit: int) -> list[str]:
        counts: dict[str, int] = defaultdict(int)
        memory_key = f"{memory_metadata_key}s"
        for memory in self.list_memories(scope):
            if memory.type.value == memory_metadata_key:
                counts[memory.content] += 2
            for value in memory.metadata.get(memory_key, []) or []:
                counts[str(value)] += 1
            if value := memory.metadata.get(memory_metadata_key):
                counts[str(value)] += 2
        rows = self.db.query(
            f"SELECT we.{column} AS values_json FROM work_events we JOIN work_sessions ws ON ws.id = we.session_id WHERE ws.scope = ?",
            (scope,),
        )
        for row in rows:
            for value in loads(row["values_json"]):
                counts[str(value)] += 1
        return [value for value, _ in sorted(counts.items(), key=lambda item: item[1], reverse=True)[:limit]]


    def _onboarding_markdown(self, packet: OnboardingPacket) -> str:
        lines = [f"# Engram Onboarding: {packet.scope}", ""]
        lines.append("## Lessons")
        lines.extend(f"- `{lesson.id}` {lesson.warning or lesson.failure}" for lesson in packet.lessons)
        lines.append("\n## Fragile Files")
        lines.extend(f"- `{item.file}` score={item.score} lessons={len(item.lessons)} memories={len(item.memories)}" for item in packet.fragile_files)
        lines.append("\n## Useful Commands")
        lines.extend(f"- `{command}`" for command in packet.useful_commands)
        lines.append("\n## Useful Tests")
        lines.extend(f"- `{test}`" for test in packet.useful_tests)
        lines.append("\n## Open Loops")
        lines.extend(f"- `{memory.id}` {memory.content}" for memory in packet.open_loops)
        return "\n".join(lines) + "\n"


    def run_eval(self, request: EvalRunRequest) -> EvalRun:
        lessons = self.list_lessons(request.scope)
        active_memories = self.list_memories(request.scope)
        cases = max(1, len(lessons))
        lesson_hits = 0
        token_savings = []
        selected_total = 0
        relevant_total = 0
        decoy_hits = 0
        decoy_total = 0
        stale_hits = 0
        stale_total = 0
        stale_seen = 0
        stale_suppressed = 0
        stale_memories = self.list_memories(request.scope, status=LifecycleState.CONTRADICTED.value) + self.list_memories(
            request.scope, status=LifecycleState.SUPERSEDED.value
        )
        for lesson in lessons:
            probe_request = ThinkRequest(
                scope=request.scope,
                goal=lesson.trigger or lesson.failure,
                task_state={"files": lesson.files, "tests": lesson.proof_tests, "mode": "eval", "include_stale_probe": True},
                budget_tokens=1200,
                intent=MemoryIntent.FULL,
            )
            probe_seeds = self._seed_candidates(probe_request.goal, probe_request.scope, MemoryIntent.FULL, include_stale=True)
            probe_expanded = self._expand_graph(probe_seeds, probe_request.scope)
            probe_ranked = sorted(probe_expanded.values(), key=lambda c: c.score, reverse=True)
            _, probe_selected, _ = self._compile_workspace(probe_request, probe_ranked, MemoryIntent.FULL)
            probe_stale_ids = {
                item.memory.id
                for item in probe_selected
                if item.memory.status in {LifecycleState.CONTRADICTED.value, LifecycleState.SUPERSEDED.value}
            }
            stale_seen += len(probe_stale_ids)
            workspace = self.think(
                ThinkRequest(
                    scope=request.scope,
                    goal=lesson.trigger or lesson.failure,
                    task_state={"files": lesson.files, "tests": lesson.proof_tests, "mode": "eval"},
                    budget_tokens=1200,
                )
            )
            trace = self.get_trace(workspace.trace_id) or {"trace": {}}
            selected_lesson_ids = set((trace.get("trace") or {}).get("lesson_ids") or [])
            if lesson.id in selected_lesson_ids:
                lesson_hits += 1
            selected_ids = {item.memory.id for item in workspace.memories}
            selected_total += len(workspace.memories)
            for item in workspace.memories:
                if self._lesson_memory_relevant(lesson, item.memory):
                    relevant_total += 1
            decoys = [
                memory
                for memory in active_memories
                if memory.type in {MemoryType.EPISODE, MemoryType.FACT, MemoryType.PREFERENCE, MemoryType.DECISION}
                if not self._lesson_memory_relevant(lesson, memory)
                and self._is_eval_decoy(memory)
            ][:10]
            decoy_total += len(decoys)
            decoy_hits += sum(1 for memory in decoys if memory.id in selected_ids)
            relevant_stale = [
                memory
                for memory in stale_memories
                if self._lesson_memory_relevant(lesson, memory)
                or self._overlap_count(lesson.trigger or lesson.failure, memory.content) > 0
            ]
            stale_hits += sum(1 for memory in relevant_stale if memory.id in selected_ids)
            stale_total += len(relevant_stale)
            stale_suppressed += len(probe_stale_ids - selected_ids)
            raw_context = "\n".join(memory.content for memory in active_memories)
            raw_tokens = self._estimate_tokens(raw_context) or 1
            mem_tokens = self._estimate_tokens(workspace.context_packet)
            token_savings.append(max(0.0, 1 - (mem_tokens / raw_tokens)))
        stale_filter_suppressed = max(0, stale_total - stale_hits)
        metrics = [
            EvalMetric(name="lesson_recall_rate", value=lesson_hits / cases),
            EvalMetric(name="precision_at_k", value=(relevant_total / selected_total) if selected_total else 1.0),
            EvalMetric(name="decoy_contamination_rate", value=(decoy_hits / decoy_total) if decoy_total else 0.0),
            EvalMetric(name="avg_token_savings", value=sum(token_savings) / len(token_savings) if token_savings else 0.0),
            EvalMetric(name="stale_suppression_rate", value=(stale_suppressed / stale_seen) if stale_seen else 1.0),
            EvalMetric(name="stale_candidates_seen", value=float(stale_seen)),
            EvalMetric(name="stale_candidates_suppressed", value=float(stale_suppressed)),
            EvalMetric(name="stale_candidates_leaked", value=float(stale_seen - stale_suppressed)),
            EvalMetric(name="stale_filter_suppression_rate", value=(stale_filter_suppressed / stale_total) if stale_total else 1.0),
            EvalMetric(name="lesson_count", value=float(len(lessons))),
        ]
        report = self._eval_report(request.scope, request.name, metrics)
        run = EvalRun(id=new_id("evl"), scope=request.scope, name=request.name, cases=cases, metrics=metrics, report_md=report, created_at=now())
        self.db.execute(
            """
            INSERT INTO eval_runs(id, scope, name, cases, metrics_json, report_md, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (run.id, run.scope, run.name, run.cases, dumps([metric.model_dump(mode="json") for metric in metrics]), report, run.created_at),
        )
        return run


    def run_benchmark(self, request: BenchmarkRunRequest) -> BenchmarkRun:
        start = time.perf_counter()
        with self.db.transaction():
            for idx in range(request.size):
                self._insert_memory(
                    MemoryCandidate(
                        type=MemoryType.FACT,
                        content=f"Benchmark memory bench_{idx:06d} stores Engram release fact fact_{idx % 37:03d}.",
                        confidence=0.9,
                        importance=0.55,
                        metadata={"benchmark": True, "index": idx},
                    ),
                    request.scope,
                    None,
                    forced_evidence=EvidenceClass.SYSTEM_CONFIG,
                )
        ingest_seconds = time.perf_counter() - start
        start = time.perf_counter()
        workspace = self.think(
            ThinkRequest(
                scope=request.scope,
                goal="Which Engram release fact helps with benchmark memory bench_000036?",
                budget_tokens=1200,
            )
        )
        think_seconds = time.perf_counter() - start
        return BenchmarkRun(
            scope=request.scope,
            size=request.size,
            ingest_seconds=round(ingest_seconds, 3),
            think_seconds=round(think_seconds, 3),
            selected=len(workspace.memories),
            packet_chars=len(workspace.context_packet),
        )


    def _lesson_memory_relevant(self, lesson: LessonCard, memory: MemoryRecord) -> bool:
        if memory.id in lesson.source_memory_ids:
            return True
        if memory.source_event_id:
            source_events = {
                row["source_event_id"]
                for row in self.db.query(
                    "SELECT source_event_id FROM memories WHERE id IN (%s)" % ",".join("?" for _ in lesson.source_memory_ids),
                    tuple(lesson.source_memory_ids),
                )
                if row["source_event_id"]
            } if lesson.source_memory_ids else set()
            if memory.source_event_id in source_events:
                return True
        memory_files = set(memory.metadata.get("files", []))
        memory_tests = set(memory.metadata.get("tests", []))
        if memory.type == MemoryType.FILE:
            memory_files.add(memory.content)
            if path := memory.metadata.get("path"):
                memory_files.add(path)
        if memory.type == MemoryType.TEST:
            memory_tests.add(memory.content)
            if test := memory.metadata.get("test"):
                memory_tests.add(test)
        return bool(memory_files & set(lesson.files)) or bool(memory_tests & set(lesson.proof_tests))


    def _is_eval_decoy(self, memory: MemoryRecord) -> bool:
        if memory.metadata.get("eval_decoy") is True:
            return True
        return "decoy" in memory.content.lower()
