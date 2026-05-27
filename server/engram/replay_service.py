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


class ReplayService(ContextService):
    def export_replay(self, scope: str = "global") -> dict[str, Any]:
        events = self.db.query("SELECT * FROM events WHERE scope = ? ORDER BY created_at", (scope,))
        return {
            "scope": scope,
            "exported_at": now(),
            "events": [
                {
                    "kind": row["kind"],
                    "actor": row["actor"],
                    "content": row["content"],
                    "metadata": loads(row["metadata_json"]),
                    "created_at": row["created_at"],
                }
                for row in events
            ],
            "lessons": [lesson.model_dump(mode="json") for lesson in self.list_lessons(scope)],
        }


    def run_replay(self, replay: dict[str, Any]) -> dict[str, Any]:
        scope = str(replay.get("scope") or "replay")
        count = 0
        for event in replay.get("events", []):
            self.observe(
                ObservedEvent(
                    scope=scope,
                    kind=event.get("kind", "user"),
                    actor=event.get("actor", "replay"),
                    content=event.get("content", ""),
                    metadata=event.get("metadata") or {},
                )
            )
            count += 1
        eval_run = self.run_eval(EvalRunRequest(scope=scope, name="replay"))
        return {"scope": scope, "events_replayed": count, "eval": eval_run.model_dump(mode="json")}


    def get_trace(self, trace_id: str) -> dict[str, Any] | None:
        rows = self.db.query("SELECT * FROM recall_traces WHERE id = ?", (trace_id,))
        if not rows:
            return None
        row = rows[0]
        return {
            "id": row["id"],
            "scope": row["scope"],
            "goal": row["goal"],
            "budget_tokens": row["budget_tokens"],
            "packet": row["packet"],
            "trace": loads(row["trace_json"]),
            "created_at": row["created_at"],
        }


    def get_workspace(self, workspace_id: str) -> dict[str, Any] | None:
        rows = self.db.query("SELECT * FROM workspaces WHERE id = ?", (workspace_id,))
        if not rows:
            return None
        row = rows[0]
        return {
            "id": row["id"],
            "trace_id": row["trace_id"],
            "scope": row["scope"],
            "goal": row["goal"],
            "budget_tokens": row["budget_tokens"],
            "packet": row["packet"],
            "created_at": row["created_at"],
        }
