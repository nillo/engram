from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class MemoryType(StrEnum):
    EPISODE = "episode"
    FACT = "fact"
    PREFERENCE = "preference"
    SKILL = "skill"
    DECISION = "decision"
    ERROR = "error"
    OPEN_LOOP = "open_loop"
    ENTITY = "entity"
    REJECTED_APPROACH = "rejected_approach"
    FIX = "fix"
    TEST = "test"
    FILE = "file"
    COMMAND = "command"
    USER_CORRECTION = "user_correction"
    WARNING = "warning"


class EventKind(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    SYSTEM = "system"
    OUTCOME = "outcome"


class LinkType(StrEnum):
    MENTIONS = "mentions"
    CAUSED_BY = "caused_by"
    UPDATES = "updates"
    CONTRADICTS = "contradicts"
    SUPPORTS = "supports"
    DEPENDS_ON = "depends_on"
    PART_OF = "part_of"
    NEXT_STEP = "next_step"
    SAME_ENTITY = "same_entity"
    SIMILAR_TO = "similar_to"
    FAILED_BECAUSE = "failed_because"
    FIXED_BY = "fixed_by"
    TESTED_BY = "tested_by"
    TOUCHES_FILE = "touches_file"
    REJECTED_FOR = "rejected_for"
    DECIDED_BY = "decided_by"
    SUPERSEDES = "supersedes"


class WorkEventKind(StrEnum):
    TASK_STARTED = "task_started"
    PLAN_PROPOSED = "plan_proposed"
    DECISION_MADE = "decision_made"
    APPROACH_REJECTED = "approach_rejected"
    FILE_REFERENCED = "file_referenced"
    COMMAND_RUN = "command_run"
    TEST_FAILED = "test_failed"
    TEST_PASSED = "test_passed"
    USER_CORRECTION = "user_correction"
    TASK_COMPLETED = "task_completed"
    NOTE = "note"


class EvidenceClass(StrEnum):
    USER_STATED = "user_stated"
    TOOL_OBSERVED = "tool_observed"
    AGENT_INFERRED = "agent_inferred"
    TEST_PROVEN = "test_proven"
    OUTCOME_CONFIRMED = "outcome_confirmed"
    SYSTEM_CONFIG = "system_config"


class LifecycleState(StrEnum):
    RAW = "raw"
    ACTIVE = "active"
    REINFORCED = "reinforced"
    SUPERSEDED = "superseded"
    CONTRADICTED = "contradicted"
    ARCHIVED = "archived"


class MemoryIntent(StrEnum):
    SKIP = "skip"
    WORKING_ONLY = "working_only"
    WORKING_AND_ERRORS = "working_and_errors"
    FULL = "full"


class MemoryPolicyMode(StrEnum):
    OFF = "off"
    ADVISORY = "advisory"
    ASSIST = "assist"
    ENFORCE = "enforce"


class PacketStyle(StrEnum):
    FULL = "full"
    SLIM = "slim"


class HookReinjectMode(StrEnum):
    OFF = "off"
    DELTA = "delta"
    FULL = "full"


class ProviderProfile(StrEnum):
    CLAUDE = "claude"
    CODEX = "codex"
    CLINE = "cline"
    OPENCODE = "opencode"
    OPENAI = "openai"
    GENERIC = "generic"


class TokenEstimationSource(StrEnum):
    PROVIDER_REPORTED = "provider_reported"
    LOCAL_TOKENIZER = "local_tokenizer"
    PROFILE_ESTIMATE = "profile_estimate"
    CHAR_FALLBACK = "char_fallback"


class SavingsConfidence(StrEnum):
    MEASURED = "measured"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"


class MemoryFeedbackSignal(StrEnum):
    HELPFUL = "helpful"
    USED = "used"
    IGNORED = "ignored"
    HARMFUL = "harmful"


class MemoryMutationAction(StrEnum):
    PIN = "pin"
    UNPIN = "unpin"
    ARCHIVE = "archive"
    REINFORCE = "reinforce"
    SUPERSEDE = "supersede"
    CONTRADICT = "contradict"


class ObservedEvent(BaseModel):
    content: str = Field(min_length=1)
    scope: str = "global"
    kind: EventKind = EventKind.USER
    actor: str = "user"
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryRecord(BaseModel):
    id: str
    type: MemoryType
    scope: str
    content: str
    source_event_id: str | None = None
    confidence: float = 0.7
    importance: float = 0.5
    status: str = "active"
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str
    last_used_at: str | None = None
    use_count: int = 0
    evidence_class: EvidenceClass = EvidenceClass.AGENT_INFERRED
    content_hash: str | None = None
    pinned: bool = False
    source_memory_ids: list[str] = Field(default_factory=list)
    superseded_by: str | None = None
    reinforced_count: int = 0
    utility_score: float = 0.0
    last_feedback_at: str | None = None
    embedding_provider: str = "hash"
    embedding_model: str = "blake2b-bow"
    embedding_dimensions: int = 64


class MemoryCandidate(BaseModel):
    type: MemoryType
    content: str
    confidence: float = 0.7
    importance: float = 0.5
    metadata: dict[str, Any] = Field(default_factory=dict)


class ObserveResponse(BaseModel):
    event_id: str
    memories: list[MemoryRecord]


class ThinkRequest(BaseModel):
    goal: str = Field(min_length=1)
    scope: str = "global"
    budget_tokens: int = Field(default=900, ge=100, le=8000)
    task_state: dict[str, Any] = Field(default_factory=dict)
    intent: MemoryIntent | None = None
    provider_profile: ProviderProfile = ProviderProfile.GENERIC
    baseline_text: str | None = None
    baseline_tokens: int | None = Field(default=None, ge=1)
    show_context_stats: bool = True
    packet_style: PacketStyle = PacketStyle.FULL
    excluded_memory_ids: list[str] = Field(default_factory=list)
    excluded_lesson_ids: list[str] = Field(default_factory=list)
    min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    min_lesson_score: int | None = Field(default=None, ge=1)


class RecallCandidate(BaseModel):
    memory: MemoryRecord
    score: float
    reasons: list[str]


class ContextStats(BaseModel):
    provider_profile: ProviderProfile = ProviderProfile.GENERIC
    packet_chars: int
    packet_bytes: int
    packet_tokens_estimated: int
    budget_tokens: int
    baseline_tokens_estimated: int | None = None
    estimated_context_savings_percent: float | None = None
    token_estimation_source: TokenEstimationSource
    savings_confidence: SavingsConfidence
    selected_memory_count: int = 0
    dropped_low_roi_count: int = 0
    abstained: bool = False
    selected_lesson_count: int = 0
    # Session-level hook metrics; filled by the hook adapter, None elsewhere.
    injection_count: int | None = None
    dedup_suppressed: int | None = None
    injected_tokens_session_total: int | None = None


class Workspace(BaseModel):
    id: str
    scope: str
    goal: str
    budget_tokens: int
    context_packet: str
    memories: list[RecallCandidate]
    trace_id: str
    context_stats: ContextStats | None = None
    lesson_ids: list[str] = Field(default_factory=list)


class CommitRequest(BaseModel):
    scope: str = "global"
    goal: str = Field(min_length=1)
    outcome: str = Field(min_length=1)
    success: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class SleepRequest(BaseModel):
    scope: str = "global"
    aggressive: bool = False


class SleepResponse(BaseModel):
    scope: str
    duplicates_archived: int
    links_created: int
    promoted_memories: int
    raw_archived: int = 0
    reinforced_memories: int = 0


class WorkStartRequest(BaseModel):
    goal: str = Field(min_length=1)
    scope: str = "global"
    agent: str = "unknown"
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorkStartResponse(BaseModel):
    session_id: str
    event_id: str


class WorkEventRequest(BaseModel):
    session_id: str
    kind: WorkEventKind
    content: str = Field(min_length=1)
    files: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    tests: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorkEventResponse(BaseModel):
    work_event_id: str
    event_id: str
    memories: list[MemoryRecord]


class WorkPrepareRequest(BaseModel):
    goal: str = Field(min_length=1)
    scope: str = "global"
    session_id: str | None = None
    files: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    budget_tokens: int = Field(default=1200, ge=100, le=8000)
    intent: MemoryIntent | None = None
    provider_profile: ProviderProfile = ProviderProfile.GENERIC
    baseline_text: str | None = None
    baseline_tokens: int | None = Field(default=None, ge=1)
    show_context_stats: bool = True
    packet_style: PacketStyle = PacketStyle.FULL
    excluded_memory_ids: list[str] = Field(default_factory=list)
    excluded_lesson_ids: list[str] = Field(default_factory=list)
    min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    min_lesson_score: int | None = Field(default=None, ge=1)


class WorkContext(BaseModel):
    workspace: Workspace
    warnings: list[MemoryRecord]
    error_book: list[MemoryRecord]


class WorkFinishRequest(BaseModel):
    session_id: str
    outcome: str = Field(min_length=1)
    # Tri-state: True/False are real outcome signals; None means "no signal"
    # (hook-driven stops without test evidence) and must not reinforce memories.
    success: bool | None = True
    remaining_risk: str | None = None
    files: list[str] = Field(default_factory=list)
    tests: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryUpdateRequest(BaseModel):
    action: MemoryMutationAction
    actor: str = "user"
    reason: str = ""
    target_memory_id: str | None = None


class MemoryFeedbackRequest(BaseModel):
    memory_id: str
    signal: MemoryFeedbackSignal
    scope: str = "global"
    actor: str = "agent"
    reason: str = ""
    session_id: str | None = None
    workspace_id: str | None = None
    trace_id: str | None = None


class MemoryFeedbackRecord(BaseModel):
    id: str
    scope: str
    memory_id: str
    session_id: str | None = None
    workspace_id: str | None = None
    trace_id: str | None = None
    signal: MemoryFeedbackSignal
    actor: str
    reason: str
    delta: float
    created_at: str


class MemoryMutationRecord(BaseModel):
    id: str
    memory_id: str
    action: str
    actor: str
    reason: str
    source_event_id: str | None = None
    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class LessonCard(BaseModel):
    id: str
    scope: str
    failure: str
    trigger: str = ""
    wrong_approach: str | None = None
    cause: str | None = None
    fix: str | None = None
    proof_tests: list[str] = Field(default_factory=list)
    warning: str = ""
    files: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    source_memory_ids: list[str] = Field(default_factory=list)
    hit_count: int = 0
    status: str = "active"
    created_at: str
    updated_at: str
    last_used_at: str | None = None
    utility_score: float = 0.0
    last_feedback_at: str | None = None


class FragilityItem(BaseModel):
    file: str
    score: float
    memories: list[str] = Field(default_factory=list)
    lessons: list[str] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
    tests: list[str] = Field(default_factory=list)
    last_seen_at: str | None = None


class FragilityReport(BaseModel):
    scope: str
    file: str | None = None
    items: list[FragilityItem] = Field(default_factory=list)


class OnboardingPacket(BaseModel):
    scope: str
    lessons: list[LessonCard] = Field(default_factory=list)
    recurring_failures: list[MemoryRecord] = Field(default_factory=list)
    fragile_files: list[FragilityItem] = Field(default_factory=list)
    useful_commands: list[str] = Field(default_factory=list)
    useful_tests: list[str] = Field(default_factory=list)
    open_loops: list[MemoryRecord] = Field(default_factory=list)
    rejected_approaches: list[MemoryRecord] = Field(default_factory=list)


class LessonPackExportRequest(BaseModel):
    scope: str = "global"
    output: str | None = None


class LessonPackImportRequest(BaseModel):
    path: str
    scope: str = "global"
    trusted: bool = False


class LessonPack(BaseModel):
    schema_version: int = 1
    product: str = "Engram"
    source_scope: str
    created_at: str
    lessons: list[LessonCard] = Field(default_factory=list)


class LessonPackImportResult(BaseModel):
    scope: str
    imported: int
    status: str
    lesson_ids: list[str] = Field(default_factory=list)


class OnboardingRequest(BaseModel):
    scope: str = "global"
    format: str = "json"
    limit: int = Field(default=8, ge=1, le=50)


class FragilityRequest(BaseModel):
    scope: str = "global"
    file: str | None = None
    limit: int = Field(default=10, ge=1, le=50)


class MemoryReviewAction(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    ARCHIVE = "archive"


class MemoryReviewItem(BaseModel):
    id: str
    scope: str
    memory_id: str
    reason: str
    status: str = "pending"
    created_at: str
    updated_at: str


class MemoryReviewUpdateRequest(BaseModel):
    action: MemoryReviewAction
    actor: str = "user"
    reason: str = ""


class EvalRunRequest(BaseModel):
    scope: str = "global"
    name: str = "default"


class EvalMetric(BaseModel):
    name: str
    value: float


class EvalRun(BaseModel):
    id: str
    scope: str
    name: str
    cases: int
    metrics: list[EvalMetric]
    report_md: str
    created_at: str


class BenchmarkRunRequest(BaseModel):
    scope: str = "bench"
    size: int = Field(default=10_000, ge=1, le=100_000)


class BenchmarkRun(BaseModel):
    scope: str
    size: int
    ingest_seconds: float
    think_seconds: float
    selected: int
    packet_chars: int


class BenchmarkAntiRepeatRequest(BaseModel):
    dataset: str = Field(min_length=1)
    output: str | None = None
    budget_tokens: int = Field(default=1400, ge=100, le=8000)


class BenchmarkLongMemEvalRequest(BaseModel):
    data: str = Field(min_length=1)
    output: str | None = None
    limit: int | None = Field(default=None, ge=1)
    budget_tokens: int = Field(default=1400, ge=100, le=8000)


class BenchmarkCompareRequest(BaseModel):
    system: str = "all"
    dataset: str = Field(min_length=1)
    output: str | None = None
    budget_tokens: int = Field(default=1400, ge=100, le=8000)
    adapter_name: str | None = None
    adapter_command: str | None = None
    adapter_config: dict[str, Any] = Field(default_factory=dict)
    adapter_timeout_seconds: int = Field(default=30, ge=1, le=600)


class BenchmarkCaseResult(BaseModel):
    scenario_id: str
    passed: bool
    metrics: dict[str, float] = Field(default_factory=dict)
    details: dict[str, Any] = Field(default_factory=dict)


class BenchmarkSuiteRun(BaseModel):
    name: str
    system: str = "engram"
    cases: int
    metrics: dict[str, float]
    case_results: list[BenchmarkCaseResult]
    report_md: str
    config: dict[str, Any] = Field(default_factory=dict)


class SetupRequest(BaseModel):
    agent: str = "all"
    dry_run: bool = True
    policy_mode: MemoryPolicyMode = MemoryPolicyMode.ASSIST
    target_dir: str | None = None


class SetupPlan(BaseModel):
    agent: str
    dry_run: bool = True
    policy_mode: MemoryPolicyMode = MemoryPolicyMode.ASSIST
    commands: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    target_files: list[str] = Field(default_factory=list)
    applied_files: list[str] = Field(default_factory=list)
    checks: list[str] = Field(default_factory=list)
