from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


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
  UNIQUE(scope, failure)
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

CREATE INDEX IF NOT EXISTS idx_events_scope_created ON events(scope, created_at);
CREATE INDEX IF NOT EXISTS idx_memories_scope_type ON memories(scope, type, status);
CREATE INDEX IF NOT EXISTS idx_memories_scope_hash ON memories(scope, type, content_hash);
CREATE INDEX IF NOT EXISTS idx_memories_status_pinned ON memories(scope, status, pinned);
CREATE INDEX IF NOT EXISTS idx_links_source ON memory_links(source_id, type);
CREATE INDEX IF NOT EXISTS idx_links_target ON memory_links(target_id, type);
CREATE INDEX IF NOT EXISTS idx_work_sessions_scope ON work_sessions(scope, status);
CREATE INDEX IF NOT EXISTS idx_work_events_session ON work_events(session_id, kind);
CREATE INDEX IF NOT EXISTS idx_wiki_pages_scope ON wiki_pages(scope, page);
CREATE INDEX IF NOT EXISTS idx_memory_mutations_memory ON memory_mutations(memory_id, created_at);
CREATE INDEX IF NOT EXISTS idx_lesson_cards_scope_status ON lesson_cards(scope, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_memory_inbox_scope_status ON memory_inbox(scope, status, created_at);
CREATE INDEX IF NOT EXISTS idx_eval_runs_scope_created ON eval_runs(scope, created_at);
"""


class Database:
    def __init__(self, path: str | Path = ".mem/mem.sqlite3") -> None:
        self.path = Path(path)
        if self.path != Path(":memory:"):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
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
            },
        )
        self.conn.commit()

    def _ensure_columns(self, table: str, columns: dict[str, str]) -> None:
        existing = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        cursor = self.conn.execute(sql, params)
        self.conn.commit()
        return cursor

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, params))


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def loads(value: str | None) -> Any:
    if not value:
        return {}
    return json.loads(value)
