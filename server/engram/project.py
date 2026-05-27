from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProjectContext:
    name: str
    root: str
    scope: str


def find_project_root(start: str | Path | None = None) -> Path:
    path = Path(start or os.getcwd()).resolve()
    if path.is_file():
        path = path.parent
    for candidate in [path, *path.parents]:
        if (candidate / ".git").exists():
            return candidate
    return path


def project_context(start: str | Path | None = None) -> ProjectContext:
    explicit_scope = os.getenv("ENGRAM_SCOPE")
    root = find_project_root(start)
    name = root.name or "project"
    return ProjectContext(name=name, root=str(root), scope=explicit_scope or name)


def project_metadata(start: str | Path | None = None) -> dict[str, str]:
    context = project_context(start)
    return {"project_name": context.name, "project_root": context.root, "project_scope": context.scope}
