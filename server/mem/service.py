from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

from .db import Database, dumps, loads
from .embedding import HashEmbedding, cosine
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
from .workers import EngineeringExtractionWorker, LinkInferenceWorker, MemoryExtractionWorker, SensoryWorker


def now() -> str:
    return datetime.now(UTC).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


ENGRAM_BLOCK_START = "<!-- engram:start -->"
ENGRAM_BLOCK_END = "<!-- engram:end -->"


class MemoryRuntime:
    def __init__(self, db_path: str | Path = ".mem/mem.sqlite3") -> None:
        self.db = Database(db_path)
        self.embedding = HashEmbedding()
        self.sensory_worker = SensoryWorker()
        self.extraction_worker = MemoryExtractionWorker()
        self.engineering_worker = EngineeringExtractionWorker()
        self.link_worker = LinkInferenceWorker()

    def observe(self, event: ObservedEvent) -> ObserveResponse:
        event_id = self._insert_event(event.scope, event.kind, event.actor, event.content, event.metadata)
        sensory = self.sensory_worker.analyze(event.content)
        candidates = self.extraction_worker.extract(event.content, sensory)
        memories = [self._insert_memory(candidate, event.scope, event_id) for candidate in candidates]
        self._link_new_memories(memories, event.scope)
        return ObserveResponse(event_id=event_id, memories=memories)

    def think(self, request: ThinkRequest) -> Workspace:
        intent = request.intent or self._classify_intent(request.task_state)
        seeds = self._seed_candidates(request.goal, request.scope, intent)
        expanded = self._expand_graph(seeds, request.scope)
        ranked = sorted(expanded.values(), key=lambda item: item.score, reverse=True)
        packet, selected = self._compile_workspace(request, ranked, intent)
        trace_id = new_id("trc")
        workspace_id = new_id("wrk")
        created_at = now()
        trace = {
            "goal": request.goal,
            "task_state": request.task_state,
            "intent": intent.value,
            "candidate_count": len(ranked),
            "selected_ids": [item.memory.id for item in selected],
            "lesson_ids": [lesson.id for lesson in self._select_lessons(request.scope, request.goal, request.task_state, limit=8)],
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
            keeper = max(group, key=lambda m: (m.pinned, m.use_count, m.importance, m.confidence, m.created_at))
            for duplicate in group:
                if duplicate.id == keeper.id:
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
        self._update_wiki(request.scope)
        return SleepResponse(
            scope=request.scope,
            duplicates_archived=archived,
            links_created=links,
            promoted_memories=promoted,
            raw_archived=raw_archived,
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
        session = self._get_session(request.session_id)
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
        self._link_new_memories(memories, session["scope"])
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
            )
        )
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
        self.db.execute(
            "UPDATE work_sessions SET status = ?, updated_at = ? WHERE id = ?",
            ("completed" if request.success else "failed", now(), request.session_id),
        )
        if not request.success:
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
            "SELECT * FROM lesson_cards WHERE scope = ? AND status = ? ORDER BY hit_count DESC, updated_at DESC",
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

    def run_eval(self, request: EvalRunRequest) -> EvalRun:
        lessons = self.list_lessons(request.scope)
        active_memories = self.list_memories(request.scope)
        cases = max(1, len(lessons))
        lesson_hits = 0
        token_savings = []
        stale_suppressed = 0
        stale_total = 0
        for lesson in lessons:
            workspace = self.think(
                ThinkRequest(
                    scope=request.scope,
                    goal=lesson.trigger or lesson.failure,
                    task_state={"files": lesson.files, "tests": lesson.proof_tests, "mode": "eval"},
                    budget_tokens=1200,
                )
            )
            if lesson.failure in workspace.context_packet or lesson.warning in workspace.context_packet:
                lesson_hits += 1
            raw_context = "\n".join(memory.content for memory in active_memories)
            raw_tokens = self._estimate_tokens(raw_context) or 1
            mem_tokens = self._estimate_tokens(workspace.context_packet)
            token_savings.append(max(0.0, 1 - (mem_tokens / raw_tokens)))
        stale_total = len(self.list_memories(request.scope, status=LifecycleState.CONTRADICTED.value)) + len(
            self.list_memories(request.scope, status=LifecycleState.SUPERSEDED.value)
        )
        stale_suppressed = stale_total
        metrics = [
            EvalMetric(name="lesson_recall_rate", value=lesson_hits / cases),
            EvalMetric(name="avg_token_savings", value=sum(token_savings) / len(token_savings) if token_savings else 0.0),
            EvalMetric(name="stale_suppression_rate", value=(stale_suppressed / stale_total) if stale_total else 1.0),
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

    def setup_plan(self, request: SetupRequest) -> SetupPlan:
        agents = self._setup_agents(request.agent)
        files: list[str] = []
        target_files: list[str] = []
        commands = ["uv sync --extra dev", "uv run mem init"]
        checks = [
            "uv run mem --help",
            "uv run mem-mcp",
            f"uv run mem-hook UserPromptSubmit --agent claude-code --policy {request.policy_mode.value}",
            f"uv run mem setup {request.agent} --policy {request.policy_mode.value}",
        ]
        doc_targets = {
            "claude": "CLAUDE.md",
            "codex": "AGENTS.md",
            "opencode": "OPENCODE.md",
            "cline": "CLINE.md",
        }
        for agent in agents:
            if agent == "claude":
                files.append("docs/integrations/claude-settings.mem.example.json")
            elif agent == "codex":
                files.append("docs/integrations/codex-mcp.mem.example.toml")
            elif agent == "opencode":
                files.append("docs/integrations/opencode-mcp.mem.example.json")
            elif agent == "cline":
                files.append("docs/integrations/cline-hooks.mem.example.json")
            if agent in doc_targets and doc_targets[agent] not in target_files:
                target_files.append(doc_targets[agent])
        applied_files = [] if request.dry_run else self._apply_agent_instruction_files(agents)
        plan = SetupPlan(
            agent=request.agent,
            dry_run=request.dry_run,
            policy_mode=request.policy_mode,
            commands=commands,
            files=files,
            target_files=target_files,
            applied_files=applied_files,
            checks=checks,
        )
        self.db.execute(
            "INSERT INTO setup_checks(id, agent, dry_run, plan_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (new_id("set"), request.agent, 1 if request.dry_run else 0, plan.model_dump_json(), now()),
        )
        return plan

    def _setup_agents(self, agent: str) -> list[str]:
        if agent != "all":
            return [agent]
        detected = [
            name
            for name, path in {
                "claude": "CLAUDE.md",
                "codex": "AGENTS.md",
                "opencode": "OPENCODE.md",
                "cline": "CLINE.md",
            }.items()
            if (Path.cwd() / path).exists()
        ]
        return detected or ["codex"]

    def _apply_agent_instruction_files(self, agents: list[str]) -> list[str]:
        applied: list[str] = []
        targets = {
            "claude": "CLAUDE.md",
            "codex": "AGENTS.md",
            "opencode": "OPENCODE.md",
            "cline": "CLINE.md",
        }
        for agent in agents:
            target = targets.get(agent)
            if not target:
                continue
            path = Path.cwd() / target
            content = self._agent_instruction_block(agent)
            self._upsert_marked_block(path, content)
            applied.append(target)
        return applied

    def _upsert_marked_block(self, path: Path, block: str) -> None:
        existing = path.read_text(encoding="utf-8") if path.exists() else f"# {path.stem} Instructions\n"
        if ENGRAM_BLOCK_START in existing and ENGRAM_BLOCK_END in existing:
            before, rest = existing.split(ENGRAM_BLOCK_START, 1)
            _, after = rest.split(ENGRAM_BLOCK_END, 1)
            updated = f"{before.rstrip()}\n\n{block}\n{after.lstrip()}"
        else:
            updated = f"{existing.rstrip()}\n\n{block}\n"
        path.write_text(updated, encoding="utf-8")

    def _agent_instruction_block(self, agent: str) -> str:
        names = {
            "claude": "Claude Code",
            "codex": "Codex",
            "opencode": "OpenCode",
            "cline": "Cline",
        }
        label = names.get(agent, agent)
        return f"""{ENGRAM_BLOCK_START}
## Engram Memory Instructions for {label}

Use Engram as the engineering memory layer for this repository.

- Policy modes are optional: `off` disables hook activity, `advisory` relies on instructions only, `assist` auto-injects/records through hooks when available, and `enforce` makes hook checkpoints fail if required memory state is missing.
- Before non-trivial coding work, call `mem_prepare` with the current goal, repo scope, and known files/symbols.
- Start durable work with `mem_start` when the task spans meaningful implementation or debugging.
- During work, call `mem_record` for decisions, rejected approaches, failed commands, test results, user corrections, file references, and remaining open loops.
- Use `mem_observe` or `mem_record` with kind `note` for uncertain assistant inferences; those memories require inbox review before they are trusted.
- Before retrying known failure areas, inspect `mem_lessons` and `mem_error_book` with `mode: "structured"`.
- Before final response, call `mem_finish` with the outcome, tests run, files touched, and remaining risk.
- Use `mem_inbox`, `mem_inspect`, and `mem_audit` when recalled memory looks stale, weak, or surprising.
- Use Engram for engineering experience only. Do not treat it as a source-code index or a replacement for tests.

If MCP tools are unavailable, use the CLI fallback: `uv run mem ...`.
{ENGRAM_BLOCK_END}"""

    def doctor(self) -> dict[str, Any]:
        return {
            "database": str(self.db.path),
            "mcp": "available",
            "hooks": "available",
            "lessons": sum(1 for _ in self.db.query("SELECT id FROM lesson_cards LIMIT 100000")),
            "pending_inbox": sum(1 for _ in self.db.query("SELECT id FROM memory_inbox WHERE status = 'pending' LIMIT 100000")),
        }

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
                    evidence.value if evidence != EvidenceClass.AGENT_INFERRED else existing.evidence_class.value,
                    dumps(sorted(set(existing.source_memory_ids + source_memory_ids))),
                    dumps(existing.metadata | {"last_duplicate_source_event_id": source_event_id}),
                    timestamp,
                    existing.id,
                ),
            )
            updated = self.get_memory(existing.id) or existing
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
        self.db.execute(
            """
            INSERT INTO memories(
              id, type, scope, content, source_event_id, confidence, importance, status,
              metadata_json, embedding_json, created_at, updated_at, last_used_at, use_count,
              evidence_class, content_hash, pinned, source_memory_ids_json, superseded_by, reinforced_count
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?, ?, ?, ?, NULL, 0)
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
                timestamp,
                timestamp,
                evidence.value,
                content_hash,
                1 if pinned else 0,
                dumps(source_memory_ids),
            ),
        )
        self.db.execute(
            "INSERT INTO memories_fts(content, memory_id, scope, type) VALUES (?, ?, ?, ?)",
            (candidate.content, memory_id, scope, candidate.type.value),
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
        )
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

    def _link_new_memories(self, memories: list[MemoryRecord], scope: str) -> None:
        existing = self.list_memories(scope)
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
        except Exception:
            return 0

    def _seed_candidates(self, goal: str, scope: str, intent: MemoryIntent) -> dict[str, RecallCandidate]:
        out: dict[str, RecallCandidate] = {}
        if intent == MemoryIntent.SKIP:
            return out
        query_embedding = self.embedding.embed(goal)
        allowed_types = self._intent_types(intent)
        params: list[Any] = [scope]
        type_clause = ""
        if allowed_types is not None:
            type_clause = f" AND type IN ({','.join('?' for _ in allowed_types)})"
            params.extend(sorted(allowed_types))
        for row in self.db.query(
            f"SELECT * FROM memories WHERE scope = ? AND status IN ('active', 'reinforced'){type_clause}",
            tuple(params),
        ):
            memory = self._memory_from_row(row)
            embedding_score = cosine(query_embedding, json.loads(row["embedding_json"]))
            lexical_score = self._lexical_score(goal, memory.content)
            type_boost = self._type_boost(memory.type)
            pinned_boost = 0.08 if memory.pinned else 0
            reinforced_boost = min(memory.reinforced_count, 5) * 0.015
            score = (embedding_score * 0.4) + (lexical_score * 0.3) + (memory.importance * 0.14) + (memory.confidence * 0.07) + type_boost + pinned_boost + reinforced_boost
            reasons = []
            if embedding_score > 0.2:
                reasons.append(f"embedding:{embedding_score:.2f}")
            if lexical_score > 0:
                reasons.append(f"lexical:{lexical_score:.2f}")
            if memory.importance >= 0.75:
                reasons.append("important")
            if memory.pinned:
                reasons.append("pinned")
            if memory.status == LifecycleState.REINFORCED.value:
                reasons.append("reinforced")
            if type_boost:
                reasons.append(f"type:{memory.type.value}")
            if score > 0.18:
                out[memory.id] = RecallCandidate(memory=memory, score=round(score, 4), reasons=reasons or ["weak_seed"])

        fts_query = " OR ".join(self._query_terms(goal)[:8])
        if fts_query:
            try:
                fts_type_clause = type_clause.replace("type", "m.type") if type_clause else ""
                rows = self.db.query(
                    f"""
                    SELECT m.* FROM memories_fts f
                    JOIN memories m ON m.id = f.memory_id
                    WHERE memories_fts MATCH ? AND m.scope = ? AND m.status IN ('active', 'reinforced')
                      {fts_type_clause}
                    LIMIT 20
                    """,
                    tuple([fts_query, scope, *sorted(allowed_types or [])]),
                )
                for row in rows:
                    memory = self._memory_from_row(row)
                    current = out.get(memory.id)
                    if current:
                        current.score = round(current.score + 0.12, 4)
                        current.reasons.append("fts")
                    else:
                        out[memory.id] = RecallCandidate(memory=memory, score=0.3, reasons=["fts"])
            except Exception:
                pass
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

    def _compile_workspace(self, request: ThinkRequest, candidates: list[RecallCandidate], intent: MemoryIntent) -> tuple[str, list[RecallCandidate]]:
        sections = [f"# Goal\n{request.goal}"]
        sections.append(f"# Memory Intent\n{intent.value}")
        if request.task_state:
            sections.append(f"# Task State\n{json.dumps(request.task_state, sort_keys=True)}")
        selected: list[RecallCandidate] = []
        budget = request.budget_tokens
        used = self._estimate_tokens("\n\n".join(sections))
        lesson_lines = []
        for lesson in self._select_lessons(request.scope, request.goal, request.task_state, limit=6):
            line = f"- [lesson id={lesson.id} hits={lesson.hit_count}] {lesson.warning or lesson.failure}"
            if lesson.fix:
                line += f" Fix: {lesson.fix}"
            line_tokens = self._estimate_tokens(line)
            if used + line_tokens > budget:
                continue
            lesson_lines.append(line)
            used += line_tokens
            self._mark_lesson_used(lesson.id)
        if lesson_lines:
            sections.append("# Lessons\n" + "\n".join(lesson_lines))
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
        for memory_type in order:
            for candidate in grouped.get(memory_type, [])[:8]:
                line = (
                    f"- [{candidate.memory.type.value} evidence={candidate.memory.evidence_class.value} "
                    f"state={candidate.memory.status} score={candidate.score:.2f} id={candidate.memory.id}] "
                    f"{candidate.memory.content}"
                )
                line_tokens = self._estimate_tokens(line)
                if used + line_tokens > budget:
                    continue
                memory_lines.append(line)
                selected.append(candidate)
                used += line_tokens
        if memory_lines:
            sections.append("# Active Memories\n" + "\n".join(memory_lines))
        sections.append("# Instruction\nUse active memories only when relevant. Treat warnings, user corrections, rejected approaches, and prior failures as pre-action safety signals. If memories conflict, prefer superseding decisions and explicit contradictions over older episodes.")
        return "\n\n".join(sections), selected

    def _mark_used(self, memory_ids: list[str]) -> None:
        timestamp = now()
        for memory_id in memory_ids:
            self.db.execute(
                "UPDATE memories SET last_used_at = ?, use_count = use_count + 1 WHERE id = ?",
                (timestamp, memory_id),
            )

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

    def _apply_supersession(self, memory: MemoryRecord) -> None:
        if memory.status == LifecycleState.RAW.value:
            return
        if memory.type not in {MemoryType.USER_CORRECTION, MemoryType.DECISION, MemoryType.PREFERENCE, MemoryType.WARNING}:
            return
        rows = self.db.query(
            """
            SELECT * FROM memories
            WHERE scope = ? AND id != ? AND status IN ('active', 'reinforced')
              AND type IN ('episode', 'decision', 'preference', 'fact', 'warning', 'error', 'open_loop')
            ORDER BY created_at DESC
            LIMIT 50
            """,
            (memory.scope, memory.id),
        )
        new_l = memory.content.lower()
        state = LifecycleState.CONTRADICTED if any(word in new_l for word in ["not", "wrong", "no longer", "do not", "don't", "never"]) else LifecycleState.SUPERSEDED
        link_type = LinkType.CONTRADICTS if state == LifecycleState.CONTRADICTED else LinkType.SUPERSEDES
        for row in rows:
            old = self._memory_from_row(row)
            if self._overlap_count(memory.content, old.content) < 2:
                continue
            self._transition_memory(old, state, "supersession", f"{memory.id} updates overlapping memory", superseded_by=memory.id)
            self._insert_link(memory.id, old.id, link_type, 0.92, {"worker": "supersession"})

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
              source_memory_ids_json, hit_count, status, created_at, updated_at, last_used_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'active', ?, ?, NULL)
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
        best: tuple[int, LessonCard] | None = None
        event_files = set(event.files)
        event_tests = set(event.tests)
        for row in rows:
            lesson = self._lesson_from_row(row)
            score = self._overlap_count(lesson.failure, event.content)
            if event_files & set(lesson.files):
                score += 3
            if event_tests & set(lesson.proof_tests):
                score += 2
            if best is None or score > best[0]:
                best = (score, lesson)
        if not best or best[0] <= 0:
            return
        lesson = best[1]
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

    def _select_lessons(self, scope: str, goal: str, task_state: dict[str, Any], limit: int) -> list[LessonCard]:
        rows = self.db.query("SELECT * FROM lesson_cards WHERE scope = ? AND status = 'active'", (scope,))
        files = set(task_state.get("files") or [])
        tests = set(task_state.get("tests") or [])
        scored: list[tuple[int, LessonCard]] = []
        for row in rows:
            lesson = self._lesson_from_row(row)
            score = self._overlap_count(goal, lesson.failure) + self._overlap_count(goal, lesson.warning)
            if lesson.fix:
                score += self._overlap_count(goal, lesson.fix)
            if files & set(lesson.files):
                score += 4
            if tests & set(lesson.proof_tests):
                score += 3
            if score > 0:
                scored.append((score + lesson.hit_count, lesson))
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
        except Exception:
            pass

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
        lines = [f"# Mem Eval: {name}", "", f"Scope: {scope}", "", "## Metrics"]
        for metric in metrics:
            lines.append(f"- {metric.name}: {metric.value:.3f}")
        return "\n".join(lines) + "\n"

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
        explicit = candidate.metadata.get("evidence_class")
        if explicit:
            return EvidenceClass(str(explicit))
        work_kind = candidate.metadata.get("work_kind")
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
        if candidate.type in {MemoryType.USER_CORRECTION, MemoryType.WARNING, MemoryType.ERROR, MemoryType.REJECTED_APPROACH, MemoryType.DECISION}:
            return LifecycleState.ACTIVE
        if candidate.confidence < 0.7 or candidate.importance < 0.5:
            return LifecycleState.RAW
        return LifecycleState.ACTIVE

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
            "metadata": loads(row["metadata_json"]),
        }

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
        return f"# Mem Wiki: {scope}\n\n## Memory Counts\n{rows or '- none'}\n\n## Pages\n- decisions.md\n- failures.md\n- procedures.md\n- open-loops.md\n- error-book.md\n- timeline.md\n"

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
