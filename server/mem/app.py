from __future__ import annotations

import os

from fastapi import FastAPI, HTTPException, Query

from .models import (
    CommitRequest,
    EvalRunRequest,
    MemoryReviewUpdateRequest,
    MemoryUpdateRequest,
    ObservedEvent,
    SetupRequest,
    SleepRequest,
    ThinkRequest,
    WorkEventRequest,
    WorkFinishRequest,
    WorkPrepareRequest,
    WorkStartRequest,
)
from .service import MemoryRuntime


def create_app() -> FastAPI:
    app = FastAPI(title="Mem", version="0.3.0")
    runtime = MemoryRuntime(os.getenv("MEM_DB_PATH", ".mem/mem.sqlite3"))

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/observe")
    def observe(event: ObservedEvent):
        return runtime.observe(event)

    @app.post("/v1/think")
    def think(request: ThinkRequest):
        return runtime.think(request)

    @app.post("/v1/commit")
    def commit(request: CommitRequest):
        return runtime.commit(request)

    @app.post("/v1/sleep")
    def sleep(request: SleepRequest):
        return runtime.sleep(request)

    @app.post("/v1/work/start")
    def work_start(request: WorkStartRequest):
        return runtime.start_work(request)

    @app.post("/v1/work/event")
    def work_event(request: WorkEventRequest):
        try:
            return runtime.record_work_event(request)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/work/prepare")
    def work_prepare(request: WorkPrepareRequest):
        return runtime.prepare_work(request)

    @app.post("/v1/work/finish")
    def work_finish(request: WorkFinishRequest):
        try:
            return runtime.finish_work(request)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/v1/error-book")
    def error_book(scope: str = Query(default="global"), mode: str = Query(default="flat")):
        return runtime.error_book(scope, mode=mode)

    @app.get("/v1/wiki")
    def wiki(scope: str = Query(default="global")):
        return runtime.list_wiki_pages(scope)

    @app.get("/v1/wiki/{page}")
    def wiki_page(page: str, scope: str = Query(default="global")):
        result = runtime.get_wiki_page(scope, page)
        if result is None:
            raise HTTPException(status_code=404, detail="wiki page not found")
        return result

    @app.get("/v1/memories")
    def memories(
        scope: str = Query(default="global"),
        type: str | None = Query(default=None),
        status: str = Query(default="active"),
    ):
        return runtime.list_memories(scope=scope, memory_type=type, status=status)

    @app.get("/v1/memories/{memory_id}")
    def memory(memory_id: str):
        result = runtime.get_memory(memory_id)
        if result is None:
            raise HTTPException(status_code=404, detail="memory not found")
        return result

    @app.patch("/v1/memories/{memory_id}")
    def update_memory(memory_id: str, request: MemoryUpdateRequest):
        try:
            return runtime.update_memory(memory_id, request)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/v1/audit")
    def audit(scope: str | None = Query(default=None), memory_id: str | None = Query(default=None)):
        return runtime.audit(scope=scope, memory_id=memory_id)

    @app.get("/v1/lessons")
    def lessons(scope: str = Query(default="global"), status: str = Query(default="active")):
        return runtime.list_lessons(scope=scope, status=status)

    @app.get("/v1/lessons/{lesson_id}")
    def lesson(lesson_id: str):
        result = runtime.get_lesson(lesson_id)
        if result is None:
            raise HTTPException(status_code=404, detail="lesson not found")
        return result

    @app.get("/v1/inbox")
    def inbox(scope: str = Query(default="global"), status: str = Query(default="pending")):
        return runtime.list_inbox(scope=scope, status=status)

    @app.patch("/v1/inbox/{review_id}")
    def update_inbox(review_id: str, request: MemoryReviewUpdateRequest):
        try:
            return runtime.update_inbox(review_id, request)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/evals/run")
    def eval_run(request: EvalRunRequest):
        return runtime.run_eval(request)

    @app.post("/v1/setup")
    def setup(request: SetupRequest):
        return runtime.setup_plan(request)

    @app.get("/v1/doctor")
    def doctor():
        return runtime.doctor()

    @app.get("/v1/replay/export")
    def replay_export(scope: str = Query(default="global")):
        return runtime.export_replay(scope)

    @app.post("/v1/replay/run")
    def replay_run(payload: dict):
        return runtime.run_replay(payload)

    @app.get("/v1/trace/{trace_id}")
    def trace(trace_id: str):
        result = runtime.get_trace(trace_id)
        if result is None:
            raise HTTPException(status_code=404, detail="trace not found")
        return result

    @app.get("/v1/workspace/{workspace_id}")
    def workspace(workspace_id: str):
        result = runtime.get_workspace(workspace_id)
        if result is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        return result

    return app


app = create_app()
