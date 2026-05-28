from __future__ import annotations

import json
import re
from collections import defaultdict
from concurrent.futures import TimeoutError as FutureTimeoutError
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


class StorageService(ContextService):
    def _insert_event(
        self,
        scope: str,
        kind: EventKind,
        actor: str,
        content: str,
        metadata: dict[str, Any],
    ) -> str:
        event_id = new_id("evt")
        self.db.execute(
            """
            INSERT INTO events(id, scope, kind, actor, content, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (event_id, scope, kind.value, actor, content, dumps(metadata), now()),
        )
        return event_id


    def _insert_memory(
        self,
        candidate: MemoryCandidate,
        scope: str,
        source_event_id: str | None,
        forced_evidence: EvidenceClass | None = None,
        forced_status: LifecycleState | None = None,
        inbox_reason: str = "raw inferred memory requires review",
    ) -> MemoryRecord:
        content_hash = self._content_hash(scope, candidate.type, candidate.content)
        evidence = forced_evidence or self._evidence_class(candidate, source_event_id)
        status = forced_status or self._admission_state(candidate, evidence)
        pinned = self._should_pin(candidate, evidence)
        source_memory_ids = [str(item) for item in candidate.metadata.get("source_memory_ids", [])]

        existing = self._find_existing_memory(scope, candidate.type, content_hash)
        if existing:
            before = existing.model_dump(mode="json")
            strongest_evidence = self._stronger_evidence(existing.evidence_class, evidence)
            next_state = existing.status
            if existing.status == LifecycleState.RAW.value and status == LifecycleState.ACTIVE.value:
                next_state = LifecycleState.ACTIVE.value
            elif existing.status in {LifecycleState.ACTIVE.value, LifecycleState.REINFORCED.value}:
                next_state = LifecycleState.REINFORCED.value
            timestamp = now()
            self.db.execute(
                """
                UPDATE memories
                SET confidence = MAX(confidence, ?),
                    importance = MAX(importance, ?),
                    status = ?,
                    pinned = MAX(pinned, ?),
                    evidence_class = ?,
                    source_memory_ids_json = ?,
                    metadata_json = ?,
                    reinforced_count = reinforced_count + 1,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    candidate.confidence,
                    candidate.importance,
                    next_state,
                    1 if pinned else 0,
                    strongest_evidence.value,
                    dumps(sorted(set(existing.source_memory_ids + source_memory_ids))),
                    dumps(existing.metadata | {"last_duplicate_source_event_id": source_event_id}),
                    timestamp,
                    existing.id,
                ),
            )
            updated = self.get_memory(existing.id) or existing
            self._sync_fts_memory(updated)
            self._record_mutation(
                updated.id,
                "reinforce",
                "admission_gate",
                "duplicate content hash",
                before,
                updated.model_dump(mode="json"),
                source_event_id,
            )
            return updated

        memory_id = new_id("mem")
        timestamp = now()
        embedding = self.embedding.embed(candidate.content)
        embedding_meta = embedder_metadata(self.embedding)
        self.db.execute(
            """
            INSERT INTO memories(
              id, type, scope, content, source_event_id, confidence, importance, status,
              metadata_json, embedding_json, embedding_provider, embedding_model, embedding_dimensions,
              created_at, updated_at, last_used_at, use_count,
              evidence_class, content_hash, pinned, source_memory_ids_json, superseded_by, reinforced_count,
              utility_score, last_feedback_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?, ?, ?, ?, NULL, 0, 0, NULL)
            """,
            (
                memory_id,
                candidate.type.value,
                scope,
                candidate.content,
                source_event_id,
                candidate.confidence,
                candidate.importance,
                status.value,
                dumps(candidate.metadata),
                json.dumps(embedding),
                embedding_meta["provider"],
                embedding_meta["model"],
                embedding_meta["dimensions"],
                timestamp,
                timestamp,
                evidence.value,
                content_hash,
                1 if pinned else 0,
                dumps(source_memory_ids),
            ),
        )
        memory = MemoryRecord(
            id=memory_id,
            type=candidate.type,
            scope=scope,
            content=candidate.content,
            source_event_id=source_event_id,
            confidence=candidate.confidence,
            importance=candidate.importance,
            status=status.value,
            metadata=candidate.metadata,
            created_at=timestamp,
            updated_at=timestamp,
            evidence_class=evidence,
            content_hash=content_hash,
            pinned=pinned,
            source_memory_ids=source_memory_ids,
            embedding_provider=str(embedding_meta["provider"]),
            embedding_model=str(embedding_meta["model"]),
            embedding_dimensions=int(embedding_meta["dimensions"]),
        )
        self._sync_fts_memory(memory)
        self._record_mutation(
            memory_id,
            "create",
            "admission_gate",
            f"admitted as {status.value}",
            {},
            memory.model_dump(mode="json"),
            source_event_id,
        )
        self._apply_supersession(memory)
        if memory.status == LifecycleState.RAW.value:
            self._create_inbox_item(memory, inbox_reason)
        return memory


    def _schedule_link_new_memories(self, memories: list[MemoryRecord], scope: str) -> None:
        memory_ids = [memory.id for memory in memories if memory.status in {LifecycleState.ACTIVE.value, LifecycleState.REINFORCED.value}]
        if not memory_ids:
            return
        self.db.after_commit(lambda: self._submit_link_job(memory_ids, scope))


    def _submit_link_job(self, memory_ids: list[str], scope: str) -> None:
        future = self.context.link_executor.submit(self._link_new_memories_by_id, memory_ids, scope)
        with self.context.link_futures_lock:
            self.context.link_futures = [item for item in self.context.link_futures if not item.done()]
            self.context.link_futures.append(future)


    def drain_link_tasks(self, timeout: float | None = 5.0) -> None:
        while True:
            with self.context.link_futures_lock:
                futures = list(self.context.link_futures)
            if not futures:
                return
            for future in futures:
                try:
                    future.result(timeout=timeout)
                except FutureTimeoutError:
                    self._record_diagnostic(
                        "link_inference_pending",
                        "background link inference did not finish before recall timeout",
                        {"pending_jobs": len(futures), "timeout_seconds": timeout},
                    )
                    with self.context.link_futures_lock:
                        self.context.link_futures = [item for item in self.context.link_futures if not item.done()]
                    return
            with self.context.link_futures_lock:
                self.context.link_futures = [item for item in self.context.link_futures if not item.done()]


    def _link_new_memories_by_id(self, memory_ids: list[str], scope: str) -> None:
        try:
            placeholders = ",".join("?" for _ in memory_ids)
            rows = self.db.query(
                f"SELECT * FROM memories WHERE scope = ? AND id IN ({placeholders}) AND status IN ('active', 'reinforced')",
                (scope, *memory_ids),
            )
            self._link_new_memories([self._memory_from_row(row) for row in rows], scope)
        except Exception as exc:
            self._record_diagnostic("link_inference_failed", str(exc), {"scope": scope, "memory_ids": memory_ids})


    def _link_new_memories(self, memories: list[MemoryRecord], scope: str) -> None:
        rows = self.db.query(
            """
            SELECT * FROM memories
            WHERE scope = ? AND status IN ('active', 'reinforced')
            ORDER BY pinned DESC, utility_score DESC, importance DESC, updated_at DESC
            LIMIT 10
            """,
            (scope,),
        )
        existing = [self._memory_from_row(row) for row in rows]
        for memory in memories:
            for other in existing:
                if memory.id == other.id:
                    continue
                link_type = self.link_worker.infer_link_type(memory.content, other.content)
                if link_type:
                    self._insert_link(memory.id, other.id, link_type, 0.7, {"worker": "graph"})
                if other.type == MemoryType.ENTITY and other.content in memory.content and other.id != memory.id:
                    self._insert_link(memory.id, other.id, LinkType.MENTIONS, 0.8, {"worker": "graph"})


    def _insert_link(self, source_id: str, target_id: str, link_type: LinkType, weight: float, metadata: dict[str, Any]) -> int:
        try:
            self.db.execute(
                """
                INSERT INTO memory_links(id, source_id, target_id, type, weight, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (new_id("lnk"), source_id, target_id, link_type.value, weight, dumps(metadata), now()),
            )
            return 1
        except Exception as exc:
            self._record_diagnostic("link_insert_failed", str(exc), {"source_id": source_id, "target_id": target_id, "type": link_type.value})
            return 0


    def _sync_fts_memory(self, memory: MemoryRecord) -> None:
        self.db.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory.id,))
        if memory.status in {LifecycleState.ACTIVE.value, LifecycleState.REINFORCED.value}:
            self.db.execute(
                "INSERT INTO memories_fts(content, memory_id, scope, type) VALUES (?, ?, ?, ?)",
                (memory.content, memory.id, memory.scope, memory.type.value),
            )


    def rebuild_fts(self, scope: str | None = None) -> dict[str, Any]:
        with self.db.transaction():
            if scope:
                self.db.execute("DELETE FROM memories_fts WHERE scope = ?", (scope,))
                rows = self.db.query(
                    "SELECT * FROM memories WHERE scope = ? AND status IN ('active', 'reinforced')",
                    (scope,),
                )
            else:
                self.db.execute("DELETE FROM memories_fts")
                rows = self.db.query("SELECT * FROM memories WHERE status IN ('active', 'reinforced')")
            count = 0
            for row in rows:
                self._sync_fts_memory(self._memory_from_row(row))
                count += 1
        return {"scope": scope, "indexed": count}


    def rebuild_embeddings(self, scope: str | None = None) -> dict[str, Any]:
        embedding_meta = embedder_metadata(self.embedding)
        if scope:
            rows = self.db.query("SELECT id, content FROM memories WHERE scope = ? ORDER BY created_at", (scope,))
        else:
            rows = self.db.query("SELECT id, content FROM memories ORDER BY created_at")
        updated = 0
        with self.db.transaction():
            for row in rows:
                vector = self.embedding.embed(row["content"])
                self.db.execute(
                    """
                    UPDATE memories
                    SET embedding_json = ?, embedding_provider = ?, embedding_model = ?,
                        embedding_dimensions = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        json.dumps(vector),
                        embedding_meta["provider"],
                        embedding_meta["model"],
                        embedding_meta["dimensions"],
                        now(),
                        row["id"],
                    ),
                )
                updated += 1
        return {"scope": scope, "updated": updated, "embedding": embedding_meta}


    def verify_integrity(self, scope: str | None = None) -> dict[str, Any]:
        scope_filter = "AND m.scope = ?" if scope else ""
        scope_params: tuple[Any, ...] = (scope,) if scope else ()
        embedding_meta = embedder_metadata(self.embedding)
        embedding_rows = self.db.query(
            "SELECT embedding_json, embedding_provider, embedding_model, embedding_dimensions FROM memories"
            + (" WHERE scope = ?" if scope else ""),
            (scope,) if scope else (),
        )
        embedding_drift_rows = 0
        for row in embedding_rows:
            try:
                dimensions = len(json.loads(row["embedding_json"]))
            except json.JSONDecodeError:
                dimensions = -1
            if (
                row["embedding_provider"] != embedding_meta["provider"]
                or row["embedding_model"] != embedding_meta["model"]
                or row["embedding_dimensions"] != embedding_meta["dimensions"]
                or dimensions != embedding_meta["dimensions"]
            ):
                embedding_drift_rows += 1
        memory_scope_clause = "WHERE scope = ?" if scope else ""
        memory_scope_params: tuple[Any, ...] = (scope,) if scope else ()
        fts_scope_clause = "WHERE scope = ?" if scope else ""
        fts_scope_params: tuple[Any, ...] = (scope,) if scope else ()
        active_memory_ids = {
            str(row["id"])
            for row in self.db.query(
                f"""
                SELECT id
                FROM memories
                {memory_scope_clause}
                {('AND' if scope else 'WHERE')} status IN ('active', 'reinforced')
                """,
                memory_scope_params,
            )
        }
        fts_memory_ids = {
            str(row["memory_id"])
            for row in self.db.query(
                f"SELECT memory_id FROM memories_fts {fts_scope_clause}",
                fts_scope_params,
            )
        }
        checks = {
            "fts_stale_rows": len(fts_memory_ids - active_memory_ids),
            "fts_missing_rows": len(active_memory_ids - fts_memory_ids),
            "orphan_links": self.db.query(
                """
                SELECT COUNT(*) AS count
                FROM memory_links l
                LEFT JOIN memories s ON s.id = l.source_id
                LEFT JOIN memories t ON t.id = l.target_id
                WHERE s.id IS NULL OR t.id IS NULL
                """
            )[0]["count"],
            "orphan_inbox_items": self.db.query(
                """
                SELECT COUNT(*) AS count
                FROM memory_inbox i
                LEFT JOIN memories m ON m.id = i.memory_id
                WHERE m.id IS NULL
                """
            )[0]["count"],
            "memories_without_mutation": self.db.query(
                f"""
                SELECT COUNT(*) AS count
                FROM memories m
                WHERE NOT EXISTS (
                  SELECT 1 FROM memory_mutations mm WHERE mm.memory_id = m.id
                )
                {scope_filter}
                """,
                scope_params,
            )[0]["count"],
            "embedding_drift_rows": embedding_drift_rows,
        }
        issues = {name: count for name, count in checks.items() if count}
        return {
            "scope": scope,
            "status": "ok" if not issues else "failed",
            "checks": checks,
            "issues": issues,
        }
