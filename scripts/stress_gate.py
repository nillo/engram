from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from engram.common import now
from engram.db import dumps
from engram.embedding import embedder_metadata
from engram.hook_adapter import HookAdapter
from engram.models import (
    MemoryFeedbackRequest,
    MemoryFeedbackSignal,
    MemoryMutationAction,
    MemoryPolicyMode,
    MemoryReviewAction,
    MemoryReviewUpdateRequest,
    MemoryUpdateRequest,
    MemoryType,
    ObservedEvent,
    SleepRequest,
    ThinkRequest,
    WorkEventKind,
    WorkEventRequest,
    WorkFinishRequest,
    WorkStartRequest,
)
from engram.service import MemoryRuntime


@contextmanager
def chdir(path: Path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


@contextmanager
def temporary_env(name: str, value: str):
    previous = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


def require_integrity(runtime: MemoryRuntime, scope: str | None, label: str) -> dict[str, Any]:
    runtime.drain_link_tasks()
    report = runtime.verify_integrity(scope)
    if report.get("status") != "ok":
        raise RuntimeError(f"{label} integrity failed: {json.dumps(report, sort_keys=True)}")
    return report


def memory_counts(runtime: MemoryRuntime, scope: str) -> dict[str, int]:
    rows = runtime.db.query(
        "SELECT status, COUNT(*) AS count FROM memories WHERE scope = ? GROUP BY status",
        (scope,),
    )
    out = {str(row["status"]): int(row["count"]) for row in rows}
    out["total"] = sum(out.values())
    return out


def run_bulk_100k(runtime: MemoryRuntime, scope: str, size: int, max_think_seconds: float) -> dict[str, Any]:
    start = time.perf_counter()
    _seed_large_memory_store(runtime, scope, size)
    ingest_seconds = round(time.perf_counter() - start, 3)
    require_integrity(runtime, scope, "bulk")
    counts = memory_counts(runtime, scope)
    if counts["total"] < size:
        raise RuntimeError(f"bulk benchmark stored {counts['total']} memories, expected at least {size}")
    start = time.perf_counter()
    workspace = runtime.think(
        ThinkRequest(
            scope=scope,
            goal="Which Engram release fact helps with benchmark memory bench_000036?",
            budget_tokens=1200,
        )
    )
    think_seconds = round(time.perf_counter() - start, 3)
    if not workspace.memories:
        raise RuntimeError("bulk benchmark recalled no memories")
    if think_seconds > max_think_seconds:
        raise RuntimeError(f"bulk think too slow: {think_seconds}s > {max_think_seconds}s")
    return {
        "scope": scope,
        "size": size,
        "ingest_seconds": ingest_seconds,
        "think_seconds": think_seconds,
        "selected": len(workspace.memories),
        "packet_chars": len(workspace.context_packet),
        "counts": counts,
    }


def _seed_large_memory_store(runtime: MemoryRuntime, scope: str, size: int, batch_size: int = 5000) -> None:
    meta = embedder_metadata(runtime.embedding)
    embedding_json = json.dumps([0.0] * int(meta["dimensions"]))
    timestamp = now()
    id_prefix = scope.rsplit("/", 1)[-1].replace("-", "_")
    with runtime.db.transaction():
        for offset in range(0, size, batch_size):
            batch = range(offset, min(size, offset + batch_size))
            memory_rows = []
            fts_rows = []
            mutation_rows = []
            for idx in batch:
                memory_id = f"mem_stress_{id_prefix}_{idx:06d}"
                content = f"Benchmark memory bench_{idx:06d} stores Engram release fact fact_{idx % 37:03d}."
                content_hash = runtime._content_hash(scope, MemoryType.FACT, content)
                memory_rows.append(
                    (
                        memory_id,
                        MemoryType.FACT.value,
                        scope,
                        content,
                        None,
                        0.9,
                        0.55,
                        "active",
                        dumps({"benchmark": True, "index": idx, "stress_seed": True}),
                        embedding_json,
                        meta["provider"],
                        meta["model"],
                        meta["dimensions"],
                        timestamp,
                        timestamp,
                        "system_config",
                        content_hash,
                        0,
                        "[]",
                    )
                )
                fts_rows.append((content, memory_id, scope, MemoryType.FACT.value))
                mutation_rows.append(
                    (
                        f"mut_stress_{id_prefix}_{idx:06d}",
                        memory_id,
                        "create",
                        "stress_seed",
                        "seeded large production stress store",
                        None,
                        "{}",
                        dumps({"id": memory_id, "status": "active", "scope": scope}),
                        timestamp,
                    )
                )
            runtime.db.conn.executemany(
                """
                INSERT INTO memories(
                  id, type, scope, content, source_event_id, confidence, importance, status,
                  metadata_json, embedding_json, embedding_provider, embedding_model, embedding_dimensions,
                  created_at, updated_at, evidence_class, content_hash, pinned, source_memory_ids_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                memory_rows,
            )
            runtime.db.conn.executemany(
                "INSERT INTO memories_fts(content, memory_id, scope, type) VALUES (?, ?, ?, ?)",
                fts_rows,
            )
            runtime.db.conn.executemany(
                """
                INSERT INTO memory_mutations(id, memory_id, action, actor, reason, source_event_id, before_json, after_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                mutation_rows,
            )


def run_drift_churn(runtime: MemoryRuntime, scope: str, cycles: int) -> dict[str, Any]:
    touched_memory_ids: list[str] = []
    approved = 0
    rejected = 0
    archived = 0
    reinforced = 0
    feedback = 0
    for cycle in range(cycles):
        session = runtime.start_work(
            WorkStartRequest(scope=scope, goal=f"Stress drift cycle {cycle}", agent="stress")
        )
        failed = runtime.record_work_event(
            WorkEventRequest(
                session_id=session.session_id,
                kind=WorkEventKind.TEST_FAILED,
                content=f"pytest failed in stress_module_{cycle % 7}.py because stale FTS drift marker {cycle} appeared.",
                files=[f"stress_module_{cycle % 7}.py"],
                commands=["uv run pytest -q"],
                tests=[f"tests/test_stress.py::test_cycle_{cycle % 7}"],
            )
        )
        fixed = runtime.record_work_event(
            WorkEventRequest(
                session_id=session.session_id,
                kind=WorkEventKind.TEST_PASSED,
                content=f"pytest passed after rebuilding the precise stress fixture for cycle {cycle}.",
                files=[f"stress_module_{cycle % 7}.py"],
                commands=["uv run pytest -q"],
                tests=[f"tests/test_stress.py::test_cycle_{cycle % 7}"],
            )
        )
        runtime.finish_work(
            WorkFinishRequest(
                session_id=session.session_id,
                outcome=f"Cycle {cycle} fixed without database drift.",
                success=True,
                files=[f"stress_module_{cycle % 7}.py"],
                tests=[f"tests/test_stress.py::test_cycle_{cycle % 7}"],
            )
        )
        observed = runtime.observe(
            ObservedEvent(
                scope=scope,
                content=f"Decision: stress cycle {cycle} uses stable lifecycle updates for stress_module_{cycle % 7}.py.",
            )
        )
        inferred = runtime.observe(
            ObservedEvent(
                scope=scope,
                kind="assistant",
                actor="assistant",
                content=f"Maybe stress cycle {cycle} inferred a weak untrusted hint.",
            )
        )
        touched_memory_ids.extend(memory.id for memory in failed.memories + fixed.memories + observed.memories + inferred.memories)

        for item in runtime.list_inbox(scope):
            action = MemoryReviewAction.APPROVE if cycle % 2 == 0 else MemoryReviewAction.REJECT
            runtime.update_inbox(item.id, MemoryReviewUpdateRequest(action=action, actor="stress", reason="stress churn"))
            approved += int(action == MemoryReviewAction.APPROVE)
            rejected += int(action == MemoryReviewAction.REJECT)

        active = runtime.list_memories(scope, status="active")
        if active:
            target = active[cycle % len(active)]
            if cycle % 5 == 0:
                runtime.update_memory(target.id, MemoryUpdateRequest(action=MemoryMutationAction.PIN, actor="stress", reason="stress pin"))
            elif cycle % 5 == 1:
                runtime.update_memory(target.id, MemoryUpdateRequest(action=MemoryMutationAction.REINFORCE, actor="stress", reason="stress reinforce"))
                reinforced += 1
            elif cycle % 5 == 2:
                runtime.feedback_memory(
                    MemoryFeedbackRequest(
                        memory_id=target.id,
                        scope=scope,
                        signal=MemoryFeedbackSignal.USED,
                        actor="stress",
                        reason="stress useful recall",
                    )
                )
                feedback += 1
            elif cycle % 5 == 3 and len(active) > 3:
                runtime.update_memory(target.id, MemoryUpdateRequest(action=MemoryMutationAction.ARCHIVE, actor="stress", reason="stress archive"))
                archived += 1

        if cycle % 3 == 0:
            runtime.sleep(SleepRequest(scope=scope, aggressive=cycle % 6 == 0))
        require_integrity(runtime, scope, f"drift-cycle-{cycle}")

    workspace = runtime.think(ThinkRequest(scope=scope, goal="What stress drift lesson should be remembered?", budget_tokens=1000))
    if not workspace.memories:
        raise RuntimeError("drift churn recall returned no memories")
    return {
        "cycles": cycles,
        "approved_inbox": approved,
        "rejected_inbox": rejected,
        "archived": archived,
        "reinforced": reinforced,
        "feedback": feedback,
        "touched_memory_ids": len(set(touched_memory_ids)),
        "selected": len(workspace.memories),
        "counts": memory_counts(runtime, scope),
    }


def _run_hook_session(db_path: Path, cwd: Path, index: int) -> int:
    adapter = HookAdapter(db_path, policy_mode=MemoryPolicyMode.ASSIST, emit_context=False)
    session_id = f"stress-hook-{index}"
    prompt_payload = {
        "session_id": session_id,
        "cwd": str(cwd),
        "prompt": f"Fix concurrent hook stress case {index}",
    }
    rc = adapter.run("UserPromptSubmit", "claude-code", prompt_payload)
    if rc:
        return rc
    failed = index % 4 == 0
    tool_payload = {
        "session_id": session_id,
        "cwd": str(cwd),
        "tool_name": "bash",
        "tool_input": {"command": f"uv run pytest tests/test_concurrent_hooks.py::test_{index}"},
        "tool_response": {
            "exit_code": 1 if failed else 0,
            "stdout": "1 failed" if failed else "1 passed",
            "stderr": "assertion failed" if failed else "",
        },
    }
    rc = adapter.run("PostToolUse", "claude-code", tool_payload)
    if rc:
        return rc
    return adapter.run(
        "Stop",
        "claude-code",
        {"session_id": session_id, "cwd": str(cwd), "response": f"Concurrent hook stress case {index} completed."},
    )


def run_concurrent_hooks(db_path: Path, scope: str, workers: int, sessions: int) -> dict[str, Any]:
    hook_cwd = db_path.parent / "hook-workspace"
    hook_cwd.mkdir(parents=True, exist_ok=True)
    with chdir(hook_cwd), temporary_env("ENGRAM_SCOPE", scope), ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(_run_hook_session, db_path, hook_cwd, index) for index in range(sessions)]
        codes = [future.result() for future in as_completed(futures)]
    failures = [code for code in codes if code != 0]
    if failures:
        raise RuntimeError(f"concurrent hooks returned non-zero codes: {failures}")
    runtime = MemoryRuntime(db_path)
    require_integrity(runtime, scope, "concurrent-hooks")
    work_sessions = runtime.db.query("SELECT COUNT(*) AS count FROM work_sessions WHERE scope = ?", (scope,))[0]["count"]
    work_events = runtime.db.query(
        """
        SELECT COUNT(*) AS count
        FROM work_events we
        JOIN work_sessions ws ON ws.id = we.session_id
        WHERE ws.scope = ?
        """,
        (scope,),
    )[0]["count"]
    hook_session_rows = runtime.db.query("SELECT COUNT(*) AS count FROM hook_sessions")[0]["count"]
    if int(work_sessions) < sessions:
        raise RuntimeError(f"expected at least {sessions} work sessions, saw {work_sessions}")
    if int(work_events) < sessions:
        raise RuntimeError(f"expected at least {sessions} work events, saw {work_events}")
    if int(hook_session_rows) < sessions:
        raise RuntimeError(f"expected at least {sessions} hook session mappings, saw {hook_session_rows}")
    return {
        "workers": workers,
        "sessions": sessions,
        "work_sessions": int(work_sessions),
        "work_events": int(work_events),
        "hook_session_rows": int(hook_session_rows),
        "counts": memory_counts(runtime, scope),
    }


def run_repeated_sleep(runtime: MemoryRuntime, scope: str, cycles: int) -> dict[str, Any]:
    seed = runtime.observe(ObservedEvent(scope=scope, content="Decision: repeated sleep keeps lifecycle and FTS stable.")).memories[0]
    seed_row = runtime.db.query("SELECT * FROM memories WHERE id = ?", (seed.id,))[0]
    columns = list(seed_row.keys())
    for index in range(min(5, max(2, cycles))):
        duplicate_id = f"mem_stressdup_{index}_{uuid4().hex[:8]}"
        values = []
        timestamp = now()
        for column in columns:
            if column == "id":
                values.append(duplicate_id)
            elif column in {"created_at", "updated_at"}:
                values.append(timestamp)
            elif column in {"use_count", "reinforced_count"}:
                values.append(0)
            else:
                values.append(seed_row[column])
        placeholders = ",".join("?" for _ in columns)
        runtime.db.execute(f"INSERT INTO memories({','.join(columns)}) VALUES ({placeholders})", tuple(values))
        clone = runtime.get_memory(duplicate_id)
        if clone is not None:
            runtime._sync_fts_memory(clone)
            runtime._record_mutation(
                duplicate_id,
                "create",
                "stress",
                "legacy duplicate seed for repeated sleep",
                {},
                clone.model_dump(mode="json"),
                clone.source_event_id,
            )

    for index in range(max(3, cycles)):
        runtime.observe(
            ObservedEvent(
                scope=scope,
                content=f"Warning: repeated sleep cycle {index} should not create database drift.",
            )
        )
    totals = []
    for cycle in range(cycles):
        response = runtime.sleep(SleepRequest(scope=scope, aggressive=cycle % 4 == 0))
        require_integrity(runtime, scope, f"sleep-cycle-{cycle}")
        totals.append(response.model_dump(mode="json"))
    final = runtime.sleep(SleepRequest(scope=scope, aggressive=True))
    require_integrity(runtime, scope, "sleep-final")
    return {"cycles": cycles, "runs": totals, "final": final.model_dump(mode="json"), "counts": memory_counts(runtime, scope)}


def run_stress_gate(
    db_path: Path,
    size: int,
    drift_cycles: int,
    hook_workers: int,
    hook_sessions: int,
    sleep_cycles: int,
    max_think_seconds: float,
) -> dict[str, Any]:
    run_id = uuid4().hex[:8]
    runtime = MemoryRuntime(db_path)
    started = time.perf_counter()
    report = {"database": str(db_path), "run_id": run_id}
    print(f"stress[{run_id}] bulk size={size}", file=sys.stderr, flush=True)
    report["bulk"] = run_bulk_100k(runtime, f"stress/bulk/{run_id}", size, max_think_seconds)
    print(f"stress[{run_id}] drift cycles={drift_cycles}", file=sys.stderr, flush=True)
    report["drift"] = run_drift_churn(runtime, f"stress/drift/{run_id}", drift_cycles)
    print(f"stress[{run_id}] hooks workers={hook_workers} sessions={hook_sessions}", file=sys.stderr, flush=True)
    report["hooks"] = run_concurrent_hooks(db_path, f"stress/hooks/{run_id}", hook_workers, hook_sessions)
    print(f"stress[{run_id}] sleep cycles={sleep_cycles}", file=sys.stderr, flush=True)
    report["sleep"] = run_repeated_sleep(runtime, f"stress/sleep/{run_id}", sleep_cycles)
    print(f"stress[{run_id}] final integrity", file=sys.stderr, flush=True)
    report["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    report["integrity"] = require_integrity(runtime, None, "final")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Engram production stress checks.")
    parser.add_argument("--db", type=Path, default=None, help="SQLite database path. Defaults to a temporary database.")
    parser.add_argument("--size", type=int, default=100_000, help="Bulk memory count for scale check.")
    parser.add_argument("--drift-cycles", type=int, default=30)
    parser.add_argument("--hook-workers", type=int, default=8)
    parser.add_argument("--hook-sessions", type=int, default=64)
    parser.add_argument("--sleep-cycles", type=int, default=25)
    parser.add_argument("--max-think-seconds", type=float, default=5.0)
    args = parser.parse_args()

    if args.db is None:
        with tempfile.TemporaryDirectory(prefix="engram-stress-") as temp:
            report = run_stress_gate(
                Path(temp) / "stress.sqlite3",
                args.size,
                args.drift_cycles,
                args.hook_workers,
                args.hook_sessions,
                args.sleep_cycles,
                args.max_think_seconds,
            )
    else:
        if args.db.exists():
            args.db.unlink()
        report = run_stress_gate(
            args.db,
            args.size,
            args.drift_cycles,
            args.hook_workers,
            args.hook_sessions,
            args.sleep_cycles,
            args.max_think_seconds,
        )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
