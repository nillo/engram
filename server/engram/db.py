from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  kind TEXT NOT NULL,
  actor TEXT NOT NULL,
  content TEXT NOT NULL,
  metadata_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  scope TEXT NOT NULL,
  content TEXT NOT NULL,
  source_event_id TEXT,
  confidence REAL NOT NULL,
  importance REAL NOT NULL,
  status TEXT NOT NULL,
  metadata_json TEXT NOT NULL,
  embedding_json TEXT NOT NULL,
  embedding_provider TEXT NOT NULL DEFAULT 'hash',
  embedding_model TEXT NOT NULL DEFAULT 'blake2b-bow',
  embedding_dimensions INTEGER NOT NULL DEFAULT 64,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  last_used_at TEXT,
  use_count INTEGER NOT NULL DEFAULT 0,
  evidence_class TEXT NOT NULL DEFAULT 'agent_inferred',
  content_hash TEXT,
  pinned INTEGER NOT NULL DEFAULT 0,
  source_memory_ids_json TEXT NOT NULL DEFAULT '[]',
  superseded_by TEXT,
  reinforced_count INTEGER NOT NULL DEFAULT 0,
  utility_score REAL NOT NULL DEFAULT 0,
  last_feedback_at TEXT,
  FOREIGN KEY(source_event_id) REFERENCES events(id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
  content,
  memory_id UNINDEXED,
  scope UNINDEXED,
  type UNINDEXED
);

CREATE TABLE IF NOT EXISTS memory_links (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  target_id TEXT NOT NULL,
  type TEXT NOT NULL,
  weight REAL NOT NULL,
  metadata_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(source_id, target_id, type),
  FOREIGN KEY(source_id) REFERENCES memories(id),
  FOREIGN KEY(target_id) REFERENCES memories(id)
);

CREATE TABLE IF NOT EXISTS recall_traces (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  goal TEXT NOT NULL,
  budget_tokens INTEGER NOT NULL,
  packet TEXT NOT NULL,
  trace_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
  id TEXT PRIMARY KEY,
  trace_id TEXT NOT NULL,
  scope TEXT NOT NULL,
  goal TEXT NOT NULL,
  budget_tokens INTEGER NOT NULL,
  packet TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(trace_id) REFERENCES recall_traces(id)
);

CREATE TABLE IF NOT EXISTS work_sessions (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  goal TEXT NOT NULL,
  agent TEXT NOT NULL,
  status TEXT NOT NULL,
  last_workspace_id TEXT,
  last_trace_id TEXT,
  metadata_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS work_events (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  event_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  content TEXT NOT NULL,
  files_json TEXT NOT NULL,
  symbols_json TEXT NOT NULL,
  commands_json TEXT NOT NULL,
  tests_json TEXT NOT NULL,
  metadata_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(session_id) REFERENCES work_sessions(id),
  FOREIGN KEY(event_id) REFERENCES events(id)
);

CREATE TABLE IF NOT EXISTS wiki_pages (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  page TEXT NOT NULL,
  content TEXT NOT NULL,
  source_memory_ids_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(scope, page)
);

CREATE TABLE IF NOT EXISTS memory_mutations (
  id TEXT PRIMARY KEY,
  memory_id TEXT NOT NULL,
  action TEXT NOT NULL,
  actor TEXT NOT NULL,
  reason TEXT NOT NULL,
  source_event_id TEXT,
  before_json TEXT NOT NULL,
  after_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(memory_id) REFERENCES memories(id),
  FOREIGN KEY(source_event_id) REFERENCES events(id)
);

CREATE TABLE IF NOT EXISTS lesson_cards (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  failure TEXT NOT NULL,
  trigger TEXT NOT NULL,
  wrong_approach TEXT,
  cause TEXT,
  fix TEXT,
  proof_tests_json TEXT NOT NULL,
  warning TEXT NOT NULL,
  files_json TEXT NOT NULL,
  commands_json TEXT NOT NULL,
  source_memory_ids_json TEXT NOT NULL,
  hit_count INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  last_used_at TEXT,
  utility_score REAL NOT NULL DEFAULT 0,
  last_feedback_at TEXT,
  UNIQUE(scope, failure)
);

CREATE TABLE IF NOT EXISTS lesson_feedback (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  lesson_id TEXT NOT NULL,
  session_id TEXT,
  workspace_id TEXT,
  trace_id TEXT,
  signal TEXT NOT NULL,
  actor TEXT NOT NULL,
  reason TEXT NOT NULL,
  delta REAL NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(lesson_id) REFERENCES lesson_cards(id),
  FOREIGN KEY(session_id) REFERENCES work_sessions(id),
  FOREIGN KEY(workspace_id) REFERENCES workspaces(id),
  FOREIGN KEY(trace_id) REFERENCES recall_traces(id)
);

CREATE TABLE IF NOT EXISTS memory_inbox (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  memory_id TEXT NOT NULL,
  reason TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(memory_id),
  FOREIGN KEY(memory_id) REFERENCES memories(id)
);

CREATE TABLE IF NOT EXISTS memory_feedback (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  memory_id TEXT NOT NULL,
  session_id TEXT,
  workspace_id TEXT,
  trace_id TEXT,
  signal TEXT NOT NULL,
  actor TEXT NOT NULL,
  reason TEXT NOT NULL,
  delta REAL NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(memory_id) REFERENCES memories(id),
  FOREIGN KEY(session_id) REFERENCES work_sessions(id),
  FOREIGN KEY(workspace_id) REFERENCES workspaces(id),
  FOREIGN KEY(trace_id) REFERENCES recall_traces(id)
);

CREATE TABLE IF NOT EXISTS eval_runs (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  name TEXT NOT NULL,
  cases INTEGER NOT NULL,
  metrics_json TEXT NOT NULL,
  report_md TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS setup_checks (
  id TEXT PRIMARY KEY,
  agent TEXT NOT NULL,
  dry_run INTEGER NOT NULL,
  plan_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_locks (
  name TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hook_sessions (
  session_key TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  injected_at TEXT,
  prompt_count INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY(session_id) REFERENCES work_sessions(id)
);

CREATE TABLE IF NOT EXISTS hook_injections (
  session_key TEXT NOT NULL,
  kind TEXT NOT NULL,
  item_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (session_key, kind, item_id)
);

CREATE INDEX IF NOT EXISTS idx_events_scope_created ON events(scope, created_at);
CREATE INDEX IF NOT EXISTS idx_memories_scope_type ON memories(scope, type, status);
CREATE INDEX IF NOT EXISTS idx_memories_scope_hash ON memories(scope, type, content_hash);
CREATE INDEX IF NOT EXISTS idx_memories_status_pinned ON memories(scope, status, pinned);
CREATE INDEX IF NOT EXISTS idx_memories_recall_priority ON memories(scope, status, pinned, utility_score, importance, use_count, updated_at);
CREATE INDEX IF NOT EXISTS idx_memories_supersession_scan ON memories(scope, status, type, created_at);
CREATE INDEX IF NOT EXISTS idx_links_source ON memory_links(source_id, type);
CREATE INDEX IF NOT EXISTS idx_links_target ON memory_links(target_id, type);
CREATE INDEX IF NOT EXISTS idx_work_sessions_scope ON work_sessions(scope, status);
CREATE INDEX IF NOT EXISTS idx_work_events_session ON work_events(session_id, kind);
CREATE INDEX IF NOT EXISTS idx_wiki_pages_scope ON wiki_pages(scope, page);
CREATE INDEX IF NOT EXISTS idx_memory_mutations_memory ON memory_mutations(memory_id, created_at);
CREATE INDEX IF NOT EXISTS idx_lesson_cards_scope_status ON lesson_cards(scope, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_memory_inbox_scope_status ON memory_inbox(scope, status, created_at);
CREATE INDEX IF NOT EXISTS idx_memory_feedback_memory ON memory_feedback(memory_id, created_at);
CREATE INDEX IF NOT EXISTS idx_memory_feedback_scope ON memory_feedback(scope, signal, created_at);
CREATE INDEX IF NOT EXISTS idx_lesson_feedback_lesson ON lesson_feedback(lesson_id, created_at);
CREATE INDEX IF NOT EXISTS idx_lesson_feedback_scope ON lesson_feedback(scope, signal, created_at);
CREATE INDEX IF NOT EXISTS idx_eval_runs_scope_created ON eval_runs(scope, created_at);
CREATE INDEX IF NOT EXISTS idx_hook_sessions_session ON hook_sessions(session_id);
CREATE INDEX IF NOT EXISTS idx_hook_injections_session ON hook_injections(session_key, created_at);
"""


class Database:
    def __init__(self, path: str | Path = ".engram/engram.sqlite3") -> None:
        self.path = Path(path)
        if self.path != Path(":memory:"):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._post_commit_callbacks: list[Callable[[], None]] = []
        self.migrate()

    def migrate(self) -> None:
        self.conn.executescript(SCHEMA)
        self._ensure_columns(
            "memories",
            {
                "evidence_class": "TEXT NOT NULL DEFAULT 'agent_inferred'",
                "content_hash": "TEXT",
                "pinned": "INTEGER NOT NULL DEFAULT 0",
                "source_memory_ids_json": "TEXT NOT NULL DEFAULT '[]'",
                "superseded_by": "TEXT",
                "reinforced_count": "INTEGER NOT NULL DEFAULT 0",
                "utility_score": "REAL NOT NULL DEFAULT 0",
                "last_feedback_at": "TEXT",
                "embedding_provider": "TEXT NOT NULL DEFAULT 'hash'",
                "embedding_model": "TEXT NOT NULL DEFAULT 'blake2b-bow'",
                "embedding_dimensions": "INTEGER NOT NULL DEFAULT 64",
            },
        )
        self._ensure_columns(
            "work_sessions",
            {
                "last_workspace_id": "TEXT",
                "last_trace_id": "TEXT",
            },
        )
        self._ensure_columns(
            "lesson_cards",
            {
                "utility_score": "REAL NOT NULL DEFAULT 0",
                "last_feedback_at": "TEXT",
            },
        )
        self._ensure_columns(
            "hook_sessions",
            {
                "injected_at": "TEXT",
                "prompt_count": "INTEGER NOT NULL DEFAULT 0",
            },
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_lesson_cards_utility ON lesson_cards(scope, status, utility_score, hit_count, updated_at)"
        )
        self.conn.commit()

    def _ensure_columns(self, table: str, columns: dict[str, str]) -> None:
        existing = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                try:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                except sqlite3.OperationalError as exc:
                    # Concurrent processes race through migrate(); losing the
                    # ALTER race is fine as long as the column exists.
                    if "duplicate column" not in str(exc).lower():
                        raise

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        for attempt in range(8):
            with self._lock:
                try:
                    cursor = self.conn.execute(sql, params)
                except Exception as exc:
                    if self._tx_depth == 0:
                        self.conn.rollback()
                    if self._is_busy(exc) and attempt < 7:
                        pass
                    else:
                        raise
                else:
                    if self._tx_depth == 0:
                        self.conn.commit()
                    return cursor
            self._sleep_before_retry(attempt)
        raise RuntimeError("unreachable sqlite execute retry state")

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self.conn.execute(sql, params))

    @contextmanager
    def transaction(self):
        with self._lock:
            outermost = self._tx_depth == 0
            if outermost:
                self._begin_immediate_with_retry()
            self._tx_depth += 1
            try:
                yield
            except Exception:
                self._tx_depth -= 1
                if outermost:
                    self.conn.rollback()
                    self._post_commit_callbacks.clear()
                raise
            else:
                self._tx_depth -= 1
                if outermost:
                    self.conn.commit()
                    callbacks = list(self._post_commit_callbacks)
                    self._post_commit_callbacks.clear()
                    for callback in callbacks:
                        callback()

    def after_commit(self, callback) -> None:
        with self._lock:
            if self._tx_depth == 0:
                callback()
            else:
                self._post_commit_callbacks.append(callback)

    def _begin_immediate_with_retry(self) -> None:
        for attempt in range(8):
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                return
            except Exception as exc:
                if self._is_busy(exc) and attempt < 7:
                    self.conn.rollback()
                    self._sleep_before_retry(attempt)
                    continue
                raise
        raise RuntimeError("unreachable sqlite transaction retry state")

    def _is_busy(self, exc: Exception) -> bool:
        if not isinstance(exc, sqlite3.OperationalError):
            return False
        message = str(exc).lower()
        return "database is locked" in message or "database is busy" in message or "locked" in message

    def _sleep_before_retry(self, attempt: int) -> None:
        time.sleep(min(0.05 * (2**attempt), 1.0))

    @contextmanager
    def runtime_lock(self, name: str, ttl_seconds: int = 60):
        owner = uuid4().hex
        with self._lock:
            timestamp = datetime.now(UTC)
            self.conn.execute("DELETE FROM runtime_locks WHERE name = ? AND expires_at < ?", (name, timestamp.isoformat()))
            try:
                self.conn.execute(
                    "INSERT INTO runtime_locks(name, owner, expires_at, updated_at) VALUES (?, ?, ?, ?)",
                    (
                        name,
                        owner,
                        (timestamp + timedelta(seconds=ttl_seconds)).isoformat(),
                        timestamp.isoformat(),
                    ),
                )
                if self._tx_depth == 0:
                    self.conn.commit()
            except sqlite3.IntegrityError as exc:
                if self._tx_depth == 0:
                    self.conn.rollback()
                raise RuntimeError(f"runtime lock is already held: {name}") from exc
        try:
            yield
        finally:
            with self._lock:
                self.conn.execute("DELETE FROM runtime_locks WHERE name = ? AND owner = ?", (name, owner))
                if self._tx_depth == 0:
                    self.conn.commit()


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def loads(value: str | None) -> Any:
    if not value:
        return {}
    return json.loads(value)
