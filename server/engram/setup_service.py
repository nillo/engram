from __future__ import annotations

import json
import os
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from .branding import PRODUCT_NAME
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
from .version import __version__


class SetupService(ContextService):
    def setup_plan(self, request: SetupRequest) -> SetupPlan:
        target_dir = Path(request.target_dir).expanduser().resolve() if request.target_dir else Path.cwd()
        server_mode = os.getenv("ENGRAM_SERVER_MODE", "local").lower()
        if not request.dry_run and (os.getenv("ENGRAM_TRUSTED_SETUP") == "1" or server_mode == "team"):
            self._validate_setup_target_dir(target_dir)
        agents = self._setup_agents(request.agent, target_dir)
        files: list[str] = []
        target_files: list[str] = []
        commands = ["uv sync --extra dev", "uv run engram init"]
        checks = [
            "uv run engram --help",
            "uv run engram-mcp",
            f"uv run engram-hook UserPromptSubmit --agent claude-code --policy {request.policy_mode.value}",
            f"uv run engram setup {request.agent} --policy {request.policy_mode.value}",
        ]
        doc_targets = {
            "claude": "CLAUDE.md",
            "codex": "AGENTS.md",
            "opencode": "OPENCODE.md",
            "cline": "CLINE.md",
        }
        for agent in agents:
            if agent == "claude":
                files.append("docs/integrations/claude-settings.engram.example.json")
            elif agent == "codex":
                files.append("docs/integrations/codex-mcp.engram.example.toml")
            elif agent == "opencode":
                files.append("docs/integrations/opencode-mcp.engram.example.json")
            elif agent == "cline":
                files.append("docs/integrations/cline-hooks.engram.example.json")
            if agent in doc_targets and doc_targets[agent] not in target_files:
                target_files.append(doc_targets[agent])
        applied_files = [] if request.dry_run else self._apply_agent_instruction_files(agents, target_dir)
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


    def _validate_setup_target_dir(self, target_dir: Path) -> None:
        home = Path.home().resolve()
        allowed = [
            Path.cwd().resolve(),
            Path(project_metadata()["project_root"]).resolve(),
            home / ".claude",
            home / ".codex",
        ]
        extra = os.getenv("ENGRAM_SETUP_ALLOWED_ROOTS", "")
        for raw in extra.split(os.pathsep):
            if raw:
                allowed.append(Path(raw).expanduser().resolve())
        if not any(target_dir == root or target_dir.is_relative_to(root) for root in allowed):
            raise ValueError(f"setup target_dir is outside allowed roots: {target_dir}")


    def _setup_agents(self, agent: str, target_dir: Path | None = None) -> list[str]:
        if agent != "all":
            return [agent]
        base = target_dir or Path.cwd()
        detected = [
            name
            for name, path in {
                "claude": "CLAUDE.md",
                "codex": "AGENTS.md",
                "opencode": "OPENCODE.md",
                "cline": "CLINE.md",
            }.items()
            if (base / path).exists()
        ]
        return detected or ["codex"]


    def _apply_agent_instruction_files(self, agents: list[str], target_dir: Path | None = None) -> list[str]:
        base = target_dir or Path.cwd()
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
            path = base / target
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
- Before non-trivial coding work, call `engram_prepare` with the current goal, repo scope, and known files/symbols.
- Start durable work with `engram_start` when the task spans meaningful implementation or debugging.
- During work, call `engram_record` for decisions, rejected approaches, failed commands, test results, user corrections, file references, and remaining open loops.
- Use `engram_observe` or `engram_record` with kind `note` for uncertain assistant inferences; those memories require inbox review before they are trusted.
- Before retrying known failure areas, inspect `engram_lessons` and `engram_error_book` with `mode: "structured"`.
- Before final response, call `engram_finish` with the outcome, tests run, files touched, and remaining risk.
- Use `engram_inbox`, `engram_inspect`, and `engram_audit` when recalled memory looks stale, weak, or surprising.
- Use Engram for engineering experience only. Do not treat it as a source-code index or a replacement for tests.

If MCP tools are unavailable, use the CLI fallback: `uv run engram ...`.
{ENGRAM_BLOCK_END}"""


    def doctor(self) -> dict[str, Any]:
        integrity = self.verify_integrity()
        warnings = []
        if os.getenv("ENGRAM_HOST", "127.0.0.1") not in {"127.0.0.1", "localhost"} and not os.getenv("ENGRAM_API_TOKEN"):
            warnings.append("ENGRAM_API_TOKEN is not set while server host may be non-local")
        if os.getenv("ENGRAM_TRUSTED_SETUP") == "1":
            warnings.append("ENGRAM_TRUSTED_SETUP=1 enables API file writes")
        return {
            "name": PRODUCT_NAME,
            "version": __version__,
            "database": str(self.db.path),
            "python": sys.version.split()[0],
            "uv": shutil.which("uv") or "missing",
            "mcp": "available",
            "hooks": "available",
            "embedding": embedder_metadata(self.embedding),
            "lessons": sum(1 for _ in self.db.query("SELECT id FROM lesson_cards LIMIT 100000")),
            "pending_inbox": sum(1 for _ in self.db.query("SELECT id FROM memory_inbox WHERE status = 'pending' LIMIT 100000")),
            "integrity": integrity,
            "warnings": warnings,
        }
