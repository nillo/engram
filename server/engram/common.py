from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime


def now() -> str:
    return datetime.now(UTC).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


ENGRAM_BLOCK_START = "<!-- engram:start -->"
ENGRAM_BLOCK_END = "<!-- engram:end -->"


REDACTED = "[REDACTED]"

# Secret patterns are intentionally structural (require key-like shape) so prose
# and ordinary tool output are not mangled. Order matters: multi-line key blocks
# and full credential formats run before the generic key=value fallback.
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Private-key block: bound the body so adversarial input with many BEGIN
    # markers and no END cannot trigger quadratic backtracking.
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]{0,8000}?-----END [A-Z ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b"), REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), REDACTED),
    # GitHub classic (ghp_/gho_/ghu_/ghs_/ghr_) and fine-grained (github_pat_) tokens.
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), REDACTED),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),
    # Preserve the matched keyword's casing rather than normalizing to "Bearer".
    (re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._-]{12,}"), r"\1 " + REDACTED),
    # Connection-string credentials. The password may itself contain '@', so
    # match greedily up to the last '@' before the host.
    (re.compile(r"(://[^:@/\s]+:)([^\s]{3,})(@[\w.\-]+)"), r"\1" + REDACTED + r"\3"),
    # key=value / key: value secrets. No closing-quote backreference, so an
    # unterminated quote ('--password="abc123) still redacts; and the value must
    # contain a digit or symbol so ordinary prose ("password: required") is kept.
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?key|auth[_-]?token|token)\b(\s*[=:]\s*)['\"]?(?=[^\s'\"]*[\d._\-/+=])[^\s'\"]{6,}['\"]?"
        ),
        r"\1\2" + REDACTED,
    ),
)


def redact_secrets(text: str) -> str:
    """Strip credential-shaped substrings from untrusted text before persistence.

    Defense against capturing API keys/tokens/passwords that appear in tool
    output or commands. Conservative by design: only structural secret formats
    are matched so ordinary engineering content survives intact.
    """
    if not text:
        return text
    redacted = text
    for pattern, replacement in _SECRET_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted
