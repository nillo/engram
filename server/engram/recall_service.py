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
from .embedding import cosine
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
    PacketStyle,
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


class RecallService(ContextService):
    def _seed_candidates(self, goal: str, scope: str, intent: MemoryIntent, include_stale: bool = False) -> dict[str, RecallCandidate]:
        out: dict[str, RecallCandidate] = {}
        if intent == MemoryIntent.SKIP:
            return out
        query_embedding = self.embedding.embed(goal)
        allowed_types = self._intent_types(intent)
        type_clause = ""
        type_params: list[Any] = []
        if allowed_types is not None:
            type_params = sorted(allowed_types)
            type_clause = f" AND type IN ({','.join('?' for _ in type_params)})"

        rows_by_id: dict[str, Any] = {}
        statuses = ("active", "reinforced", "contradicted", "superseded") if include_stale else ("active", "reinforced")
        status_clause = ",".join("?" for _ in statuses)
        for row in self.db.query(
            f"""
            SELECT * FROM memories
            WHERE scope = ? AND status IN ({status_clause}) {type_clause}
            ORDER BY pinned DESC, utility_score DESC, importance DESC, use_count DESC, updated_at DESC
            LIMIT 400
            """,
            tuple([scope, *statuses, *type_params]),
        ):
            rows_by_id[row["id"]] = row

        fts_ids: set[str] = set()
        fts_query = " OR ".join(self._query_terms(goal)[:8])
        if fts_query:
            try:
                fts_type_clause = type_clause.replace("type", "m.type") if type_clause else ""
                rows = self.db.query(
                    f"""
                    SELECT m.* FROM memories_fts f
                    JOIN memories m ON m.id = f.memory_id
                    WHERE memories_fts MATCH ? AND m.scope = ? AND m.status IN ({status_clause})
                      {fts_type_clause}
                    ORDER BY m.pinned DESC, m.utility_score DESC, m.importance DESC, m.updated_at DESC
                    LIMIT 80
                    """,
                    tuple([fts_query, scope, *statuses, *type_params]),
                )
                for row in rows:
                    rows_by_id[row["id"]] = row
                    fts_ids.add(row["id"])
            except Exception as exc:
                self._record_diagnostic("fts_query_failed", str(exc), {"scope": scope, "query": fts_query})

        for row in rows_by_id.values():
            memory = self._memory_from_row(row)
            embedding_score = cosine(query_embedding, json.loads(row["embedding_json"])) if self._row_embedding_matches_active(row) else 0.0
            lexical_score = self._lexical_score(goal, memory.content)
            type_boost = self._type_boost(memory.type)
            pinned_boost = 0.08 if memory.pinned else 0
            reinforced_boost = min(memory.reinforced_count, 5) * 0.015
            utility_boost = max(-0.12, min(0.16, memory.utility_score * 0.16))
            evidence_boost = self._evidence_boost(memory.evidence_class)
            fts_boost = 0.12 if memory.id in fts_ids else 0
            raw_score = (
                (embedding_score * 0.36)
                + (lexical_score * 0.3)
                + (memory.importance * 0.13)
                + (memory.confidence * 0.06)
                + type_boost
                + pinned_boost
                + reinforced_boost
                + utility_boost
                + evidence_boost
                + fts_boost
            )
            decay = self._decay_factor(
                memory.created_at,
                memory.updated_at,
                memory.last_used_at,
                memory.last_feedback_at,
                reinforced=memory.status == LifecycleState.REINFORCED.value or memory.reinforced_count > 0 or memory.utility_score > 0.2,
                pinned=memory.pinned,
            )
            if memory.type in {
                MemoryType.WARNING,
                MemoryType.USER_CORRECTION,
                MemoryType.REJECTED_APPROACH,
                MemoryType.ERROR,
            }:
                decay_multiplier = 0.75 + (0.25 * decay)
            else:
                decay_multiplier = 0.45 + (0.55 * decay)
            score = raw_score * decay_multiplier
            reasons = []
            if embedding_score > 0.2:
                reasons.append(f"embedding:{embedding_score:.2f}")
            if lexical_score > 0:
                reasons.append(f"lexical:{lexical_score:.2f}")
            if memory.id in fts_ids:
                reasons.append("fts")
            if memory.importance >= 0.75:
                reasons.append("important")
            if memory.pinned:
                reasons.append("pinned")
            if memory.status == LifecycleState.REINFORCED.value:
                reasons.append("reinforced")
            if memory.utility_score != 0:
                reasons.append(f"utility:{memory.utility_score:.2f}")
            if decay < 0.98:
                reasons.append(f"decay:{decay:.2f}")
            if type_boost:
                reasons.append(f"type:{memory.type.value}")
            has_direct_signal = (
                lexical_score > 0
                or memory.id in fts_ids
                or memory.pinned
                or memory.utility_score > 0
                or embedding_score > 0.2
                or memory.importance >= 0.75
                or memory.type in {
                    MemoryType.WARNING,
                    MemoryType.USER_CORRECTION,
                    MemoryType.REJECTED_APPROACH,
                    MemoryType.ERROR,
                }
            )
            if score > 0.18 and has_direct_signal:
                out[memory.id] = RecallCandidate(memory=memory, score=round(score, 4), reasons=reasons or ["weak_seed"])
        return out


    def _expand_graph(self, seeds: dict[str, RecallCandidate], scope: str) -> dict[str, RecallCandidate]:
        out = dict(seeds)
        frontier = list(seeds.values())[:30]
        for candidate in frontier:
            rows = self.db.query(
                """
                SELECT
                  l.id AS link_id,
                  l.source_id AS link_source_id,
                  l.target_id AS link_target_id,
                  l.type AS link_type,
                  l.weight AS link_weight,
                  l.metadata_json AS link_metadata_json,
                  l.created_at AS link_created_at,
                  m.*
                FROM memory_links l
                JOIN memories m ON m.id = CASE WHEN l.source_id = ? THEN l.target_id ELSE l.source_id END
                WHERE (l.source_id = ? OR l.target_id = ?) AND m.scope = ? AND m.status IN ('active', 'reinforced')
                """,
                (candidate.memory.id, candidate.memory.id, candidate.memory.id, scope),
            )
            for row in rows:
                memory = self._memory_from_row(row)
                link_type = row["link_type"]
                boost = float(row["link_weight"]) * self._link_boost(link_type)
                score = round(candidate.score * 0.55 + boost, 4)
                if memory.id not in out or out[memory.id].score < score:
                    out[memory.id] = RecallCandidate(memory=memory, score=score, reasons=[f"graph:{link_type}", f"from:{candidate.memory.id}"])
        return out


    def _compile_workspace(
        self, request: ThinkRequest, candidates: list[RecallCandidate], intent: MemoryIntent
    ) -> tuple[str, list[RecallCandidate], list[LessonCard]]:
        slim = request.packet_style == PacketStyle.SLIM
        sections: list[str] = []
        if not slim:
            sections.append(f"# Goal\n{request.goal}")
            project = project_metadata()
            sections.append(f"# Project\nscope={request.scope}\nname={project['project_name']}\nroot={project['project_root']}")
            sections.append(f"# Memory Intent\n{intent.value}")
            if request.task_state:
                sections.append(f"# Task State\n{json.dumps(request.task_state, sort_keys=True)}")
        selected: list[RecallCandidate] = []
        budget = request.budget_tokens
        if slim:
            # Reserve room for the one-line header built after selection.
            used = self._estimate_tokens(f"# Engram Memory (scope={request.scope}, 99 lessons, 99 memories)")
        else:
            used = self._estimate_tokens("\n\n".join(sections))
        selected_lessons = self._select_lessons(
            request.scope,
            request.goal,
            request.task_state,
            limit=6,
            excluded=set(request.excluded_lesson_ids),
            min_raw_score=request.min_lesson_score if request.min_lesson_score is not None else 1,
        )
        lesson_source_ids = {memory_id for lesson in selected_lessons for memory_id in lesson.source_memory_ids}
        lesson_files = {file for lesson in selected_lessons for file in lesson.files}
        lesson_tests = {test for lesson in selected_lessons for test in lesson.proof_tests}
        lesson_lines = []
        packet_lessons: list[LessonCard] = []
        lesson_header_tokens = self._estimate_tokens("# Lessons\n") if selected_lessons else 0
        if lesson_header_tokens:
            used += lesson_header_tokens
        for lesson in selected_lessons:
            line = f"- [lesson id={lesson.id} hits={lesson.hit_count}] {lesson.warning or lesson.failure}"
            if lesson.wrong_approach:
                line += f" Avoid: {lesson.wrong_approach}"
            if lesson.fix:
                line += f" Fix: {lesson.fix}"
            if lesson.proof_tests:
                line += f" Tests: {', '.join(lesson.proof_tests[:2])}"
            if lesson.files:
                line += f" Files: {', '.join(lesson.files[:2])}"
            line_tokens = self._estimate_tokens(line)
            if used + line_tokens > budget:
                continue
            lesson_lines.append(line)
            packet_lessons.append(lesson)
            used += line_tokens
            self._mark_lesson_used(lesson.id)
        if lesson_lines:
            sections.append(("## Lessons\n" if slim else "# Lessons\n") + "\n".join(lesson_lines))
        grouped: dict[str, list[RecallCandidate]] = defaultdict(list)
        for candidate in candidates:
            grouped[candidate.memory.type.value].append(candidate)
        order = [
            MemoryType.WARNING.value,
            MemoryType.USER_CORRECTION.value,
            MemoryType.REJECTED_APPROACH.value,
            MemoryType.OPEN_LOOP.value,
            MemoryType.DECISION.value,
            MemoryType.FIX.value,
            MemoryType.TEST.value,
            MemoryType.COMMAND.value,
            MemoryType.PREFERENCE.value,
            MemoryType.FACT.value,
            MemoryType.SKILL.value,
            MemoryType.ERROR.value,
            MemoryType.FILE.value,
            MemoryType.ENTITY.value,
            MemoryType.EPISODE.value,
        ]
        memory_lines = []
        memory_header_charged = False
        memory_line_count = 0
        for memory_type in order:
            for candidate in grouped.get(memory_type, [])[:8]:
                memory = candidate.memory
                memory_files = set(memory.metadata.get("files", []))
                memory_tests = set(memory.metadata.get("tests", []))
                if memory.type == MemoryType.FILE:
                    memory_files.add(memory.content)
                    if path := memory.metadata.get("path"):
                        memory_files.add(str(path))
                if memory.type == MemoryType.TEST:
                    memory_tests.add(memory.content)
                    if test := memory.metadata.get("test"):
                        memory_tests.add(str(test))
                covered_by_lesson = (
                    memory.id in lesson_source_ids
                    or bool(memory_files & lesson_files)
                    or bool(memory_tests & lesson_tests)
                )
                if covered_by_lesson and memory.type in {
                    MemoryType.WARNING,
                    MemoryType.ERROR,
                    MemoryType.REJECTED_APPROACH,
                    MemoryType.FIX,
                    MemoryType.TEST,
                    MemoryType.FILE,
                    MemoryType.EPISODE,
                }:
                    continue
                if memory_line_count >= 12:
                    break
                if slim:
                    line = f"- [{candidate.memory.type.value} id={candidate.memory.id}] {candidate.memory.content}"
                else:
                    line = (
                        f"- [{candidate.memory.type.value} evidence={candidate.memory.evidence_class.value} "
                        f"state={candidate.memory.status} score={candidate.score:.2f} id={candidate.memory.id}] "
                        f"{candidate.memory.content}"
                    )
                line_tokens = self._estimate_tokens(line)
                if not memory_header_charged:
                    line_tokens += self._estimate_tokens("# Active Memories\n")
                if used + line_tokens > budget:
                    continue
                memory_lines.append(line)
                selected.append(candidate)
                used += line_tokens
                memory_header_charged = True
                memory_line_count += 1
            if memory_line_count >= 12:
                break
        if memory_lines:
            sections.append(("## Memories\n" if slim else "# Active Memories\n") + "\n".join(memory_lines))
        if slim:
            # True abstain: nothing relevant means an empty packet, not headers.
            if not lesson_lines and not memory_lines:
                return "", selected, packet_lessons
            header = f"# Engram Memory (scope={request.scope}, {len(lesson_lines)} lessons, {len(memory_lines)} memories)"
            return "\n\n".join([header, *sections]), selected, packet_lessons
        instruction = "# Instruction\nUse active memories only when relevant. Treat warnings, user corrections, rejected approaches, and prior failures as pre-action safety signals. If memories conflict, prefer superseding decisions and explicit contradictions over older episodes."
        if used + self._estimate_tokens(instruction) <= budget:
            sections.append(instruction)
        return "\n\n".join(sections), selected, packet_lessons


    def _with_project_metadata(self, metadata: dict[str, Any]) -> dict[str, Any]:
        if metadata.get("project"):
            return metadata
        return {**metadata, "project": project_metadata()}


    def _mark_used(self, memory_ids: list[str]) -> None:
        timestamp = now()
        for memory_id in memory_ids:
            self.db.execute(
                "UPDATE memories SET last_used_at = ?, use_count = use_count + 1 WHERE id = ?",
                (timestamp, memory_id),
            )
