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
)
from .project import project_metadata


class LessonService(ContextService):
    def _update_lesson_cards(
        self,
        scope: str,
        kind: WorkEventKind,
        event: WorkEventRequest,
        memories: list[MemoryRecord],
    ) -> None:
        source_ids = [memory.id for memory in memories]
        if kind == WorkEventKind.TEST_FAILED:
            self._upsert_lesson(
                scope=scope,
                failure=event.content,
                trigger=event.content,
                warning=f"Prior failure: {event.content}",
                files=event.files,
                commands=event.commands,
                proof_tests=[],
                source_memory_ids=source_ids,
            )
        elif kind == WorkEventKind.APPROACH_REJECTED:
            self._upsert_lesson(
                scope=scope,
                failure=event.content,
                trigger=event.content,
                wrong_approach=event.content,
                warning=f"Do not repeat rejected approach: {event.content}",
                files=event.files,
                commands=event.commands,
                proof_tests=[],
                source_memory_ids=source_ids,
            )
        elif kind == WorkEventKind.TASK_COMPLETED:
            self._update_recent_lesson(scope, event, fix=event.content, source_memory_ids=source_ids)
        elif kind == WorkEventKind.TEST_PASSED:
            self._update_recent_lesson(scope, event, proof_tests=event.tests or [event.content], source_memory_ids=source_ids)


    def _upsert_lesson(
        self,
        scope: str,
        failure: str,
        trigger: str,
        warning: str,
        files: list[str],
        commands: list[str],
        proof_tests: list[str],
        source_memory_ids: list[str],
        wrong_approach: str | None = None,
        cause: str | None = None,
        fix: str | None = None,
    ) -> LessonCard:
        timestamp = now()
        existing = self.db.query("SELECT * FROM lesson_cards WHERE scope = ? AND failure = ?", (scope, failure))
        if existing:
            lesson = self._lesson_from_row(existing[0])
            merged_files = sorted(set(lesson.files + files))
            merged_commands = sorted(set(lesson.commands + commands))
            merged_tests = sorted(set(lesson.proof_tests + proof_tests))
            merged_sources = sorted(set(lesson.source_memory_ids + source_memory_ids))
            self.db.execute(
                """
                UPDATE lesson_cards SET
                  trigger = COALESCE(NULLIF(?, ''), trigger),
                  wrong_approach = COALESCE(?, wrong_approach),
                  cause = COALESCE(?, cause),
                  fix = COALESCE(?, fix),
                  proof_tests_json = ?,
                  warning = COALESCE(NULLIF(?, ''), warning),
                  files_json = ?,
                  commands_json = ?,
                  source_memory_ids_json = ?,
                  updated_at = ?
                WHERE id = ?
                """,
                (
                    trigger,
                    wrong_approach,
                    cause,
                    fix,
                    dumps(merged_tests),
                    warning,
                    dumps(merged_files),
                    dumps(merged_commands),
                    dumps(merged_sources),
                    timestamp,
                    lesson.id,
                ),
            )
            return self.get_lesson(lesson.id) or lesson
        lesson = LessonCard(
            id=new_id("les"),
            scope=scope,
            failure=failure,
            trigger=trigger,
            wrong_approach=wrong_approach,
            cause=cause,
            fix=fix,
            proof_tests=proof_tests,
            warning=warning,
            files=files,
            commands=commands,
            source_memory_ids=source_memory_ids,
            created_at=timestamp,
            updated_at=timestamp,
        )
        self.db.execute(
            """
            INSERT INTO lesson_cards(
              id, scope, failure, trigger, wrong_approach, cause, fix,
              proof_tests_json, warning, files_json, commands_json,
                  source_memory_ids_json, hit_count, status, created_at, updated_at, last_used_at,
                  utility_score, last_feedback_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'active', ?, ?, NULL, 0, NULL)
            """,
            (
                lesson.id,
                lesson.scope,
                lesson.failure,
                lesson.trigger,
                lesson.wrong_approach,
                lesson.cause,
                lesson.fix,
                dumps(lesson.proof_tests),
                lesson.warning,
                dumps(lesson.files),
                dumps(lesson.commands),
                dumps(lesson.source_memory_ids),
                lesson.created_at,
                lesson.updated_at,
            ),
        )
        return lesson


    def _update_recent_lesson(
        self,
        scope: str,
        event: WorkEventRequest,
        fix: str | None = None,
        proof_tests: list[str] | None = None,
        source_memory_ids: list[str] | None = None,
    ) -> None:
        rows = self.db.query(
            """
            SELECT * FROM lesson_cards
            WHERE scope = ? AND status = 'active'
            ORDER BY updated_at DESC
            LIMIT 20
            """,
            (scope,),
        )
        best: tuple[int, int, bool, LessonCard] | None = None
        event_files = set(event.files)
        event_tests = set(event.tests)
        for row in rows:
            lesson = self._lesson_from_row(row)
            content_overlap = self._overlap_count(lesson.failure, event.content)
            score = content_overlap
            has_file_match = bool(event_files & set(lesson.files))
            has_test_match = bool(event_tests & set(lesson.proof_tests))
            has_artifact_match = has_file_match or has_test_match
            if has_file_match:
                score += 3
            if has_test_match:
                score += 2
            if best is None or score > best[0]:
                best = (score, content_overlap, has_artifact_match, lesson)
        if not best:
            return
        _, content_overlap, has_artifact_match, lesson = best
        has_file_match = bool(event_files & set(lesson.files))
        has_test_match = bool(event_tests & set(lesson.proof_tests))
        if content_overlap < 8 and not (has_artifact_match and content_overlap >= 2) and not (has_file_match and has_test_match):
            return
        self._upsert_lesson(
            scope=scope,
            failure=lesson.failure,
            trigger=lesson.trigger,
            warning=lesson.warning,
            wrong_approach=lesson.wrong_approach,
            cause=lesson.cause,
            fix=fix or lesson.fix,
            files=event.files or lesson.files,
            commands=event.commands or lesson.commands,
            proof_tests=proof_tests or lesson.proof_tests,
            source_memory_ids=source_memory_ids or [],
        )


    def _select_lessons(
        self,
        scope: str,
        goal: str,
        task_state: dict[str, Any],
        limit: int,
        excluded: set[str] | frozenset[str] = frozenset(),
        min_raw_score: int = 1,
    ) -> list[LessonCard]:
        rows = self.db.query("SELECT * FROM lesson_cards WHERE scope = ? AND status = 'active'", (scope,))
        files = set(task_state.get("files") or [])
        tests = set(task_state.get("tests") or [])
        scored: list[tuple[float, LessonCard]] = []
        for row in rows:
            lesson = self._lesson_from_row(row)
            if lesson.id in excluded:
                continue
            score = self._overlap_count(goal, lesson.failure) + self._overlap_count(goal, lesson.warning)
            if lesson.fix:
                score += self._overlap_count(goal, lesson.fix)
            if files & set(lesson.files):
                score += 4
            if tests & set(lesson.proof_tests):
                score += 3
            if score >= min_raw_score:
                decay = self._decay_factor(
                    lesson.created_at,
                    lesson.updated_at,
                    lesson.last_used_at,
                    lesson.last_feedback_at,
                    reinforced=lesson.hit_count > 2 or lesson.utility_score > 0.2,
                )
                scored.append(((score + lesson.hit_count + (lesson.utility_score * 4)) * (0.8 + (0.2 * decay)), lesson))
        return [lesson for _, lesson in sorted(scored, key=lambda pair: pair[0], reverse=True)[:limit]]


    def find_lessons_for_failure(
        self,
        scope: str,
        failure_text: str,
        files: list[str] | None = None,
        before: str | None = None,
        limit: int = 1,
    ) -> list[LessonCard]:
        """Match a fresh failure against prior Lesson Cards for reactive recall.

        `before` excludes lessons created at/after that timestamp so the lesson
        upserted from the current session's own failures cannot match itself.
        Acceptance is lexical-overlap-primary: the hash embedder is a 64-dim
        lexical sketch, so cosine alone is only trusted from a semantic embedder.
        """
        rows = self.db.query("SELECT * FROM lesson_cards WHERE scope = ? AND status = 'active'", (scope,))
        file_set = set(files or [])
        failure_embedding = self.embedding.embed(failure_text)
        semantic_embedder = embedder_metadata(self.embedding).get("provider") != "hash"
        scored: list[tuple[float, LessonCard]] = []
        for row in rows:
            lesson = self._lesson_from_row(row)
            if before and lesson.created_at >= before:
                continue
            reference = " ".join(filter(None, [lesson.failure, lesson.warning, lesson.wrong_approach or ""]))
            overlap = self._overlap_count(failure_text, reference)
            similarity = cosine(failure_embedding, self.embedding.embed(lesson.failure))
            file_match = bool(file_set & set(lesson.files))
            accepted = (
                overlap >= 4
                or (overlap >= 2 and (file_match or similarity >= 0.5))
                or (semantic_embedder and similarity >= 0.75)
            )
            if not accepted:
                continue
            actionable = bool(lesson.fix or lesson.wrong_approach or lesson.cause or lesson.proof_tests) or lesson.hit_count >= 1
            if not actionable:
                # A bare restatement of a never-surfaced failure is not a card.
                continue
            rank = overlap + (similarity * 2) + (3 if file_match else 0) + min(lesson.hit_count, 3)
            scored.append((rank, lesson))
        return [lesson for _, lesson in sorted(scored, key=lambda pair: pair[0], reverse=True)[:limit]]


    def _mark_lesson_used(self, lesson_id: str) -> None:
        self.db.execute(
            "UPDATE lesson_cards SET hit_count = hit_count + 1, last_used_at = ?, updated_at = ? WHERE id = ?",
            (now(), now(), lesson_id),
        )


    def _create_inbox_item(self, memory: MemoryRecord, reason: str) -> None:
        try:
            timestamp = now()
            self.db.execute(
                """
                INSERT INTO memory_inbox(id, scope, memory_id, reason, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'pending', ?, ?)
                """,
                (new_id("rev"), memory.scope, memory.id, reason, timestamp, timestamp),
            )
        except Exception as exc:
            self._record_diagnostic("inbox_create_failed", str(exc), {"memory_id": memory.id, "scope": memory.scope})


    def _record_diagnostic(self, code: str, message: str, metadata: dict[str, Any]) -> None:
        try:
            self.db.execute(
                """
                INSERT INTO events(id, scope, kind, actor, content, metadata_json, created_at)
                VALUES (?, ?, 'system', 'engram', ?, ?, ?)
                """,
                (
                    new_id("evt"),
                    str(metadata.get("scope") or "diagnostics"),
                    f"Diagnostic {code}: {message}",
                    dumps({"code": code, **metadata}),
                    now(),
                ),
            )
        except Exception:
            return


    def _lesson_from_row(self, row: Any) -> LessonCard:
        return LessonCard(
            id=row["id"],
            scope=row["scope"],
            failure=row["failure"],
            trigger=row["trigger"],
            wrong_approach=row["wrong_approach"],
            cause=row["cause"],
            fix=row["fix"],
            proof_tests=loads(row["proof_tests_json"]),
            warning=row["warning"],
            files=loads(row["files_json"]),
            commands=loads(row["commands_json"]),
            source_memory_ids=loads(row["source_memory_ids_json"]),
            hit_count=row["hit_count"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_used_at=row["last_used_at"],
            utility_score=row["utility_score"],
            last_feedback_at=row["last_feedback_at"],
        )


    def _review_from_row(self, row: Any) -> MemoryReviewItem:
        return MemoryReviewItem(
            id=row["id"],
            scope=row["scope"],
            memory_id=row["memory_id"],
            reason=row["reason"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


    def _eval_report(self, scope: str, name: str, metrics: list[EvalMetric]) -> str:
        lines = [f"# Engram Eval: {name}", "", f"Scope: {scope}", "", "## Metrics"]
        for metric in metrics:
            lines.append(f"- {metric.name}: {metric.value:.3f}")
        return "\n".join(lines) + "\n"
