from __future__ import annotations

from pathlib import Path
from typing import Any

from .context import RuntimeContext
from .lesson_service import LessonService
from .lifecycle_service import LifecycleService
from .recall_service import RecallService
from .replay_service import ReplayService
from .runtime_api import RuntimeApiService
from .setup_service import SetupService
from .storage_service import StorageService
from .utility_service import UtilityService


class MemoryRuntime:
    def __init__(self, db_path: str | Path = ".engram/engram.sqlite3") -> None:
        self.context = RuntimeContext.create(db_path)
        self.context.facade = self
        self.services = {
            "runtime": RuntimeApiService(self.context),
            "setup": SetupService(self.context),
            "replay": ReplayService(self.context),
            "storage": StorageService(self.context),
            "recall": RecallService(self.context),
            "lifecycle": LifecycleService(self.context),
            "lesson": LessonService(self.context),
            "utility": UtilityService(self.context),
        }
        self._method_services = self._build_method_map()

    @property
    def db(self):
        return self.context.db

    @property
    def embedding(self):
        return self.context.embedding

    @embedding.setter
    def embedding(self, value):
        self.context.embedding = value

    @property
    def link_worker(self):
        return self.context.link_worker

    @property
    def context_meter(self):
        return self.context.context_meter

    def _build_method_map(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for service in self.services.values():
            for cls in reversed(type(service).mro()):
                if cls.__name__ in {"object", "ContextService"}:
                    continue
                for name, value in cls.__dict__.items():
                    if callable(value) and not name.startswith("__"):
                        out[name] = service
        return out

    def __getattr__(self, name: str) -> Any:
        service = self._method_services.get(name)
        if service is None:
            raise AttributeError(name)
        return getattr(service, name)
