from __future__ import annotations

import uuid
from datetime import UTC, datetime


def now() -> str:
    return datetime.now(UTC).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


ENGRAM_BLOCK_START = "<!-- engram:start -->"
ENGRAM_BLOCK_END = "<!-- engram:end -->"
