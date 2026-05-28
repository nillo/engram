from __future__ import annotations

import os
import time
from collections import defaultdict, deque

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .branding import DEFAULT_DB_PATH, PRODUCT_NAME
from .version import __version__
from .models import (
    BenchmarkRunRequest,
    CommitRequest,
    EvalRunRequest,
    FragilityRequest,
    LessonPackExportRequest,
    LessonPackImportRequest,
    MemoryFeedbackRequest,
    MemoryReviewUpdateRequest,
    MemoryUpdateRequest,
    ObservedEvent,
    OnboardingRequest,
    SetupRequest,
    SleepRequest,
    ThinkRequest,
    WorkEventRequest,
    WorkFinishRequest,
    WorkPrepareRequest,
    WorkStartRequest,
)
from .project import project_metadata
from .service import MemoryRuntime


def create_app() -> FastAPI:
    app = FastAPI(title=PRODUCT_NAME, version=__version__)
    cors_origins = [origin.strip() for origin in os.getenv("ENGRAM_CORS_ORIGINS", "").split(",") if origin.strip()]
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_methods=["GET", "POST", "PATCH"],
            allow_headers=["authorization", "content-type"],
        )
    token = os.getenv("ENGRAM_API_TOKEN")
    if os.getenv("ENGRAM_SERVER_MODE", "local").lower() == "team":
        if not token:
            raise RuntimeError("team mode requires ENGRAM_API_TOKEN")
        if "ENGRAM_DB_PATH" not in os.environ:
            raise RuntimeError("team mode requires explicit ENGRAM_DB_PATH")
    max_body_bytes = int(os.getenv("ENGRAM_MAX_BODY_BYTES", "1048576"))
    rate_limit = int(os.getenv("ENGRAM_RATE_LIMIT_PER_MINUTE", "120"))
    request_times: dict[str, deque[float]] = defaultdict(deque)

    @app.middleware("http")
    async def hardening(request: Request, call_next):
        if request.url.path == "/health":
            return await call_next(request)
        if token and request.method != "OPTIONS" and request.headers.get("authorization") != f"Bearer {token}":
            return JSONResponse({"detail": "missing or invalid bearer token"}, status_code=401)
        length = request.headers.get("content-length")
        if length:
            try:
                content_length = int(length)
            except ValueError:
                return JSONResponse({"detail": "invalid content-length"}, status_code=400)
            if content_length > max_body_bytes:
                return JSONResponse({"detail": "request too large"}, status_code=413)
        if request.method in {"POST", "PATCH", "DELETE"} and rate_limit > 0:
            key = request.client.host if request.client else "local"
            now_ts = time.monotonic()
            bucket = request_times[key]
            while bucket and now_ts - bucket[0] > 60:
                bucket.popleft()
            if len(bucket) >= rate_limit:
                return JSONResponse({"detail": "rate limit exceeded"}, status_code=429)
            bucket.append(now_ts)
        response = await call_next(request)
        response.headers.setdefault("x-content-type-options", "nosniff")
        response.headers.setdefault("cache-control", "no-store")
        return response
    runtime = MemoryRuntime(os.getenv("ENGRAM_DB_PATH", DEFAULT_DB_PATH))

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    def ready():
        report = runtime.doctor()
        integrity = report.get("integrity", {})
        warnings = report.get("warnings", [])
        status = "ok" if integrity.get("status") == "ok" and not warnings else "degraded"
        return {
            "status": status,
            "version": report.get("version"),
            "database": report.get("database"),
            "integrity": integrity.get("status"),
            "warnings": warnings,
        }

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

    @app.post("/v1/feedback")
    def feedback(request: MemoryFeedbackRequest):
        try:
            return runtime.feedback_memory(request)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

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

    @app.post("/v1/lessons/export")
    def lessons_export(request: LessonPackExportRequest):
        return runtime.export_lesson_pack(request)

    @app.post("/v1/lessons/import")
    def lessons_import(request: LessonPackImportRequest):
        try:
            return runtime.import_lesson_pack(request)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/v1/lessons/{lesson_id}")
    def lesson(lesson_id: str):
        result = runtime.get_lesson(lesson_id)
        if result is None:
            raise HTTPException(status_code=404, detail="lesson not found")
        return result

    @app.get("/v1/inbox")
    def inbox(scope: str = Query(default="global"), status: str = Query(default="pending")):
        return runtime.list_inbox(scope=scope, status=status)

    @app.get("/v1/onboard")
    def onboard(
        scope: str = Query(default="global"),
        format: str = Query(default="json"),
        limit: int = Query(default=8, ge=1, le=50),
    ):
        return runtime.onboarding_packet(OnboardingRequest(scope=scope, format=format, limit=limit))

    @app.get("/v1/fragility")
    def fragility(
        scope: str = Query(default="global"),
        file: str | None = Query(default=None),
        limit: int = Query(default=10, ge=1, le=50),
    ):
        return runtime.fragility_report(FragilityRequest(scope=scope, file=file, limit=limit))

    @app.patch("/v1/inbox/{review_id}")
    def update_inbox(review_id: str, request: MemoryReviewUpdateRequest):
        try:
            return runtime.update_inbox(review_id, request)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/evals/run")
    def eval_run(request: EvalRunRequest):
        return runtime.run_eval(request)

    @app.post("/v1/benchmarks/run")
    def benchmark_run(request: BenchmarkRunRequest):
        return runtime.run_benchmark(request)

    @app.get("/v1/projects/current")
    def current_project():
        return project_metadata()

    @app.post("/v1/setup")
    def setup(request: SetupRequest):
        if not request.dry_run and os.getenv("ENGRAM_TRUSTED_SETUP") != "1":
            raise HTTPException(status_code=403, detail="set ENGRAM_TRUSTED_SETUP=1 or use the local CLI to write setup files")
        try:
            return runtime.setup_plan(request)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/v1/doctor")
    def doctor():
        return runtime.doctor()

    @app.post("/v1/fts/rebuild")
    def fts_rebuild(scope: str | None = Query(default=None)):
        return runtime.rebuild_fts(scope)

    @app.post("/v1/embeddings/rebuild")
    def embeddings_rebuild(scope: str | None = Query(default=None)):
        return runtime.rebuild_embeddings(scope)

    @app.get("/v1/integrity/verify")
    def integrity_verify(scope: str | None = Query(default=None)):
        return runtime.verify_integrity(scope)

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
