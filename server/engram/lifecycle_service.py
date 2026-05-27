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


class LifecycleService(ContextService):
    def _find_existing_memory(self, scope: str, memory_type: MemoryType, content_hash: str) -> MemoryRecord | None:
        rows = self.db.query(
            """
            SELECT * FROM memories
            WHERE scope = ? AND type = ? AND content_hash = ?
              AND status IN ('raw', 'active', 'reinforced')
            ORDER BY pinned DESC, reinforced_count DESC, importance DESC, created_at DESC
            LIMIT 1
            """,
            (scope, memory_type.value, content_hash),
        )
        return self._memory_from_row(rows[0]) if rows else None


    def _record_mutation(
        self,
        memory_id: str,
        action: str,
        actor: str,
        reason: str,
        before: dict[str, Any],
        after: dict[str, Any],
        source_event_id: str | None = None,
    ) -> None:
        self.db.execute(
            """
            INSERT INTO memory_mutations(id, memory_id, action, actor, reason, source_event_id, before_json, after_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (new_id("mut"), memory_id, action, actor, reason, source_event_id, dumps(before), dumps(after), now()),
        )


    def _mutation_from_row(self, row: Any) -> MemoryMutationRecord:
        return MemoryMutationRecord(
            id=row["id"],
            memory_id=row["memory_id"],
            action=row["action"],
            actor=row["actor"],
            reason=row["reason"],
            source_event_id=row["source_event_id"],
            before=loads(row["before_json"]),
            after=loads(row["after_json"]),
            created_at=row["created_at"],
        )


    def _set_memory_fields(self, memory: MemoryRecord, fields: dict[str, Any], actor: str, reason: str, action: str) -> None:
        before = memory.model_dump(mode="json")
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = list(fields.values())
        values.extend([now(), memory.id])
        self.db.execute(f"UPDATE memories SET {assignments}, updated_at = ? WHERE id = ?", tuple(values))
        updated = self.get_memory(memory.id) or memory
        self._sync_fts_memory(updated)
        self._record_mutation(memory.id, action, actor, reason, before, updated.model_dump(mode="json"))


    def _transition_memory(
        self,
        memory: MemoryRecord,
        state: LifecycleState,
        actor: str,
        reason: str,
        superseded_by: str | None = None,
    ) -> None:
        before = memory.model_dump(mode="json")
        self.db.execute(
            "UPDATE memories SET status = ?, superseded_by = COALESCE(?, superseded_by), updated_at = ? WHERE id = ?",
            (state.value, superseded_by, now(), memory.id),
        )
        updated = self.get_memory(memory.id) or memory
        self._sync_fts_memory(updated)
        self._record_mutation(memory.id, state.value, actor, reason, before, updated.model_dump(mode="json"))


    def _reinforce_memory(self, memory: MemoryRecord, actor: str, reason: str) -> None:
        before = memory.model_dump(mode="json")
        self.db.execute(
            """
            UPDATE memories
            SET status = CASE WHEN status = 'raw' THEN 'active' ELSE 'reinforced' END,
                reinforced_count = reinforced_count + 1,
                importance = MIN(1.0, importance + 0.03),
                updated_at = ?
            WHERE id = ?
            """,
            (now(), memory.id),
        )
        updated = self.get_memory(memory.id) or memory
        self._sync_fts_memory(updated)
        self._record_mutation(memory.id, "reinforce", actor, reason, before, updated.model_dump(mode="json"))


    def _archive_stale_raw(self, scope: str, aggressive: bool) -> int:
        cutoff = (datetime.now(UTC) - timedelta(days=30)).isoformat()
        if aggressive:
            rows = self.db.query(
                "SELECT * FROM memories WHERE scope = ? AND status = 'raw' AND pinned = 0 AND use_count = 0",
                (scope,),
            )
        else:
            rows = self.db.query(
                """
                SELECT * FROM memories
                WHERE scope = ? AND status = 'raw' AND pinned = 0 AND use_count = 0 AND created_at < ?
                """,
                (scope, cutoff),
            )
        archived = 0
        for row in rows:
            self._transition_memory(self._memory_from_row(row), LifecycleState.ARCHIVED, "sleep", "stale raw memory")
            archived += 1
        return archived


    def _archive_low_utility(self, scope: str, aggressive: bool) -> int:
        if not aggressive:
            return 0
        rows = self.db.query(
            """
            SELECT * FROM memories
            WHERE scope = ? AND status IN ('active', 'reinforced')
              AND pinned = 0 AND utility_score <= -0.5
            """,
            (scope,),
        )
        archived = 0
        for row in rows:
            self._transition_memory(self._memory_from_row(row), LifecycleState.ARCHIVED, "sleep", "low utility")
            archived += 1
        return archived


    def _apply_supersession(self, memory: MemoryRecord) -> None:
        if memory.status == LifecycleState.RAW.value:
            return
        if memory.type not in {MemoryType.USER_CORRECTION, MemoryType.DECISION, MemoryType.PREFERENCE, MemoryType.WARNING}:
            return
        allowed_old_types = {memory.type.value}
        if memory.type == MemoryType.USER_CORRECTION:
            allowed_old_types |= {
                MemoryType.EPISODE.value,
                MemoryType.DECISION.value,
                MemoryType.PREFERENCE.value,
                MemoryType.FACT.value,
                MemoryType.WARNING.value,
                MemoryType.ERROR.value,
                MemoryType.OPEN_LOOP.value,
            }
        elif memory.type == MemoryType.WARNING:
            allowed_old_types |= {MemoryType.ERROR.value, MemoryType.REJECTED_APPROACH.value}
        rows = self.db.query(
            f"""
            SELECT * FROM memories
            WHERE scope = ? AND id != ? AND status IN ('active', 'reinforced')
              AND type IN ({','.join('?' for _ in allowed_old_types)})
            ORDER BY created_at DESC
            LIMIT 50
            """,
            (memory.scope, memory.id, *sorted(allowed_old_types)),
        )
        new_l = memory.content.lower()
        contradiction_markers = ["wrong", "incorrect", "no longer", "do not", "don't", "never", "instead of", "replace"]
        has_correction_intent = memory.type in {MemoryType.USER_CORRECTION, MemoryType.WARNING} or any(word in new_l for word in contradiction_markers)
        superseded = 0
        cap = 3
        new_embedding = self.embedding.embed(memory.content)
        with self.db.runtime_lock(f"supersession:{memory.scope}", ttl_seconds=30):
            eligible: list[tuple[int, float, MemoryRecord]] = []
            affected: list[dict[str, Any]] = []
            for row in rows:
                old = self._memory_from_row(row)
                if old.source_event_id and old.source_event_id == memory.source_event_id:
                    continue
                overlap = self._overlap_count(memory.content, old.content)
                new_term_count = len(set(self._query_terms(memory.content)))
                old_term_count = len(set(self._query_terms(old.content)))
                overlap_floor = min(8, max(4, min(new_term_count, old_term_count) - 1))
                if overlap < overlap_floor:
                    continue
                similarity = cosine(new_embedding, self.embedding.embed(old.content))
                if similarity < 0.25:
                    continue
                eligible.append((overlap, similarity, old))
            for overlap, similarity, old in sorted(eligible, key=lambda item: (item[0], item[1], item[2].importance), reverse=True):
                if superseded >= cap:
                    self._record_diagnostic(
                        "supersession_cap_hit",
                        f"Supersession for {memory.id} capped at {cap} memories",
                        {"scope": memory.scope, "memory_id": memory.id, "candidate_count": len(rows), "cap": cap},
                    )
                    break
                state = LifecycleState.CONTRADICTED if has_correction_intent else LifecycleState.SUPERSEDED
                link_type = LinkType.CONTRADICTS if state == LifecycleState.CONTRADICTED else LinkType.SUPERSEDES
                self._transition_memory(
                    old,
                    state,
                    "supersession",
                    f"{memory.id} updates overlapping memory with overlap={overlap} similarity={similarity:.2f}",
                    superseded_by=memory.id,
                )
                self._insert_link(
                    memory.id,
                    old.id,
                    link_type,
                    0.92,
                    {"worker": "supersession", "overlap": overlap, "similarity": round(similarity, 4)},
                )
                affected.append(
                    {
                        "memory_id": old.id,
                        "state": state.value,
                        "link_type": link_type.value,
                        "overlap": overlap,
                        "similarity": round(similarity, 4),
                    }
                )
                superseded += 1
            if affected:
                self._record_mutation(
                    memory.id,
                    "supersession_event",
                    "supersession",
                    f"{memory.id} superseded {len(affected)} overlapping memories",
                    {},
                    {
                        "source_memory_id": memory.id,
                        "affected_memory_ids": [item["memory_id"] for item in affected],
                        "affected": affected,
                        "cap": cap,
                    },
                    memory.source_event_id,
                )


    def _structured_error_entry(self, memory: MemoryRecord) -> dict[str, Any]:
        linked_rows = self.db.query(
            """
            SELECT m.*, l.type AS link_type FROM memory_links l
            JOIN memories m ON m.id = CASE WHEN l.source_id = ? THEN l.target_id ELSE l.source_id END
            WHERE (l.source_id = ? OR l.target_id = ?) AND m.scope = ?
            """,
            (memory.id, memory.id, memory.id, memory.scope),
        )
        linked = [self._memory_from_row(row) for row in linked_rows]
        fixes = [item for item in linked if item.type == MemoryType.FIX]
        tests = [item for item in linked if item.type == MemoryType.TEST]
        rejected = [item for item in linked if item.type == MemoryType.REJECTED_APPROACH]
        if not fixes:
            fixes = self._nearby_error_book_memories(memory, MemoryType.FIX)
        if not tests:
            tests = self._nearby_error_book_memories(memory, MemoryType.TEST)
        return {
            "id": memory.id,
            "failure": memory.content,
            "cause": rejected[0].content if rejected else memory.metadata.get("cause"),
            "fix": fixes[0].content if fixes else memory.metadata.get("fix"),
            "proof_test": tests[0].content if tests else (memory.metadata.get("tests") or [None])[0],
            "warning": memory.content if memory.type == MemoryType.WARNING else None,
            "source_ids": [memory.id, *[item.id for item in linked[:8]]],
            "last_seen": memory.last_used_at or memory.updated_at,
        }


    def _nearby_error_book_memories(self, memory: MemoryRecord, memory_type: MemoryType) -> list[MemoryRecord]:
        rows = self.db.query(
            """
            SELECT * FROM memories
            WHERE scope = ? AND type = ? AND status IN ('active', 'reinforced')
            ORDER BY created_at DESC
            LIMIT 20
            """,
            (memory.scope, memory_type.value),
        )
        scored: list[tuple[int, MemoryRecord]] = []
        memory_files = set(memory.metadata.get("files") or [])
        memory_tests = set(memory.metadata.get("tests") or [])
        for row in rows:
            candidate = self._memory_from_row(row)
            candidate_files = set(candidate.metadata.get("files") or [])
            candidate_tests = set(candidate.metadata.get("tests") or [])
            score = self._overlap_count(memory.content, candidate.content)
            if memory_files & candidate_files:
                score += 2
            if memory_tests & candidate_tests:
                score += 2
            if score > 0:
                scored.append((score, candidate))
        return [item for _, item in sorted(scored, key=lambda pair: pair[0], reverse=True)]
