from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .context_meter import ContextMeter
from .db import Database
from .embedding import Embedder, create_embedder
from .workers import EngineeringExtractionWorker, LinkInferenceWorker, MemoryExtractionWorker, SensoryWorker


@dataclass
class RuntimeContext:
    db: Database
    sleep_lock: threading.RLock
    embedding: Embedder
    sensory_worker: SensoryWorker
    extraction_worker: MemoryExtractionWorker
    engineering_worker: EngineeringExtractionWorker
    link_worker: LinkInferenceWorker
    context_meter: ContextMeter
    link_executor: ThreadPoolExecutor
    link_futures: list[Future]
    link_futures_lock: threading.Lock
    facade: Any | None = None

    @classmethod
    def create(cls, db_path: str | Path) -> RuntimeContext:
        return cls(
            db=Database(db_path),
            sleep_lock=threading.RLock(),
            embedding=create_embedder(),
            sensory_worker=SensoryWorker(),
            extraction_worker=MemoryExtractionWorker(),
            engineering_worker=EngineeringExtractionWorker(),
            link_worker=LinkInferenceWorker(),
            context_meter=ContextMeter(),
            link_executor=ThreadPoolExecutor(max_workers=1, thread_name_prefix="engram-linker"),
            link_futures=[],
            link_futures_lock=threading.Lock(),
        )


class ContextService:
    def __init__(self, context: RuntimeContext) -> None:
        self.context = context

    @property
    def db(self) -> Database:
        return self.context.db

    @property
    def _sleep_lock(self) -> threading.RLock:
        return self.context.sleep_lock

    @property
    def embedding(self) -> Embedder:
        return self.context.embedding

    @property
    def sensory_worker(self) -> SensoryWorker:
        return self.context.sensory_worker

    @property
    def extraction_worker(self) -> MemoryExtractionWorker:
        return self.context.extraction_worker

    @property
    def engineering_worker(self) -> EngineeringExtractionWorker:
        return self.context.engineering_worker

    @property
    def link_worker(self) -> LinkInferenceWorker:
        return self.context.link_worker

    @property
    def context_meter(self) -> ContextMeter:
        return self.context.context_meter

    def __getattr__(self, name: str) -> Any:
        if self.context.facade is None:
            raise AttributeError(name)
        return getattr(self.context.facade, name)
