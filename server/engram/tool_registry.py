from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from .models import (
    BenchmarkAntiRepeatRequest,
    BenchmarkCompareRequest,
    BenchmarkLongMemEvalRequest,
    BenchmarkRunRequest,
    ContextStats,
    EventKind,
    EvalRunRequest,
    FragilityRequest,
    LessonPackExportRequest,
    LessonPackImportRequest,
    MemoryFeedbackRequest,
    MemoryFeedbackSignal,
    MemoryIntent,
    MemoryMutationAction,
    MemoryPolicyMode,
    MemoryReviewAction,
    MemoryReviewUpdateRequest,
    MemoryUpdateRequest,
    ObservedEvent,
    OnboardingRequest,
    ProviderProfile,
    SetupRequest,
    SleepRequest,
    ThinkRequest,
    WorkContext,
    WorkEventKind,
    WorkEventRequest,
    WorkFinishRequest,
    WorkPrepareRequest,
    WorkStartRequest,
    Workspace,
)


class RegistryModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScopeRequest(RegistryModel):
    scope: str = "global"


class OptionalScopeRequest(RegistryModel):
    scope: str | None = None


class TraceRequest(RegistryModel):
    trace_id: str


class MemoryListRequest(RegistryModel):
    scope: str = "global"
    type: str | None = None
    status: str = "active"


class AuditRequest(RegistryModel):
    scope: str | None = None
    memory_id: str | None = None


class ErrorBookRequest(RegistryModel):
    scope: str = "global"
    mode: str = "flat"


class MemoryCommandRequest(RegistryModel):
    memory_id: str
    action: MemoryMutationAction | None = None
    target_memory_id: str | None = None
    actor: str = "cli"
    reason: str = ""


class LessonListRequest(RegistryModel):
    scope: str = "global"
    status: str = "active"


class InboxCommandRequest(RegistryModel):
    scope: str = "global"
    status: str = "pending"
    review_id: str | None = None
    action: MemoryReviewAction | None = None
    actor: str = "cli"
    reason: str = ""


class ReplayRunRequest(RegistryModel):
    path: str | None = None


class InitRequest(RegistryModel):
    pass


@dataclass(frozen=True)
class CliArg:
    flags: tuple[str, ...]
    kwargs: dict[str, Any] = field(default_factory=dict)
    field_name: str | None = None


@dataclass(frozen=True)
class CommandSpec:
    name: str
    description: str
    model: type[BaseModel]
    handler: Callable[[Any, BaseModel], Any]
    cli_path: tuple[str, ...] | None = None
    cli_args: tuple[CliArg, ...] = ()
    mcp: bool = True

    @property
    def mcp_name(self) -> str:
        return self.name


def _model_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema.setdefault("type", "object")
    schema.pop("title", None)
    return schema


def _json(value: Any) -> str:
    if hasattr(value, "model_dump_json"):
        return value.model_dump_json(indent=2)
    if isinstance(value, list):
        return json.dumps([item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in value], indent=2)
    return json.dumps(value, indent=2)


def _format_stat_value(value: Any) -> str:
    if value is None:
        return "unavailable"
    if hasattr(value, "value"):
        return str(value.value)
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def render_context_stats_table(stats: ContextStats | None) -> str:
    if stats is None:
        rows = [("Status", "context stats hidden")]
    else:
        savings = (
            f"{stats.estimated_context_savings_percent:.2f}%"
            if stats.estimated_context_savings_percent is not None
            else "unavailable"
        )
        rows = [
            ("Packet tokens", stats.packet_tokens_estimated),
            ("Baseline tokens", stats.baseline_tokens_estimated),
            ("Savings", savings),
            ("Confidence", stats.savings_confidence),
            ("Budget", stats.budget_tokens),
            ("Selected memories", stats.selected_memory_count),
            ("Selected lessons", stats.selected_lesson_count),
            ("Dropped candidates", stats.dropped_low_roi_count),
            ("Estimation source", stats.token_estimation_source),
            ("Provider profile", stats.provider_profile),
        ]
        if stats.injection_count is not None:
            rows.append(("Session injections", stats.injection_count))
        if stats.dedup_suppressed is not None:
            rows.append(("Dedup suppressed", stats.dedup_suppressed))
        if stats.injected_tokens_session_total is not None:
            rows.append(("Session tokens injected", stats.injected_tokens_session_total))
    label_width = max(len(label) for label, _ in rows)
    value_width = max(len(_format_stat_value(value)) for _, value in rows)
    separator = f"{'-' * label_width}  {'-' * value_width}"
    lines = ["Engram Context Savings", separator]
    lines.extend(f"{label.ljust(label_width)}  {_format_stat_value(value)}" for label, value in rows)
    return "\n".join(lines)


def _render_workspace_table(workspace: Workspace) -> str:
    sections = [workspace.context_packet, render_context_stats_table(workspace.context_stats)]
    return "\n\n".join(section for section in sections if section)


def _render_work_context_table(context: WorkContext) -> str:
    sections = [
        _render_workspace_table(context.workspace),
        "\n".join(
            [
                "Engram Prepare Summary",
                "----------------------",
                f"Warnings           {len(context.warnings)}",
                f"Error book entries {len(context.error_book)}",
            ]
        )
    ]
    return "\n\n".join(sections)


def _table(value: Any) -> str:
    if isinstance(value, WorkContext):
        return _render_work_context_table(value)
    if isinstance(value, Workspace):
        return _render_workspace_table(value)
    return _json(value)


def _with_scope(payload: dict[str, Any], default_scope: str) -> dict[str, Any]:
    return payload | {"scope": payload.get("scope") or default_scope}


def _require_found(value: object, label: str, item_id: str) -> object:
    if value is None:
        raise ValueError(f"{label} not found: {item_id}")
    return value


def _dispatch(runtime: Any, spec: CommandSpec, payload: dict[str, Any], default_scope: str) -> Any:
    data = _with_scope(payload, default_scope) if "scope" in spec.model.model_fields else payload
    request = spec.model(**data)
    return spec.handler(runtime, request)


def _run_anti_repeat_benchmark(runtime: Any, request: BenchmarkAntiRepeatRequest) -> Any:
    from tempfile import TemporaryDirectory

    from .benchmarks import run_anti_repeat_benchmark
    from .service import MemoryRuntime

    with TemporaryDirectory(prefix="engram-anti-repeat-") as tmp:
        return run_anti_repeat_benchmark(MemoryRuntime(Path(tmp) / "bench.sqlite3"), request)


def _run_longmemeval_benchmark(runtime: Any, request: BenchmarkLongMemEvalRequest) -> Any:
    from tempfile import TemporaryDirectory

    from .benchmarks import run_longmemeval_benchmark
    from .service import MemoryRuntime

    with TemporaryDirectory(prefix="engram-longmemeval-") as tmp:
        return run_longmemeval_benchmark(MemoryRuntime(Path(tmp) / "bench.sqlite3"), request)


def _run_compare_benchmark(runtime: Any, request: BenchmarkCompareRequest) -> Any:
    from tempfile import TemporaryDirectory

    from .benchmarks import run_compare_benchmark
    from .service import MemoryRuntime

    with TemporaryDirectory(prefix="engram-compare-") as tmp:
        return run_compare_benchmark(MemoryRuntime(Path(tmp) / "bench.sqlite3"), request)


COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec(
        name="engram_observe",
        description="Observe raw user, assistant, tool, system, or outcome content through the memory admission gate.",
        model=ObservedEvent,
        handler=lambda runtime, request: runtime.observe(request),
        cli_path=("observe",),
        cli_args=(
            CliArg(("content",)),
            CliArg(("--scope",), {"default": None}),
            CliArg(("--kind",), {"choices": [kind.value for kind in EventKind], "default": EventKind.USER.value}),
            CliArg(("--actor",), {"default": "user"}),
        ),
    ),
    CommandSpec(
        name="engram_think",
        description="Recall a compact context packet for a goal without starting an engineering work session.",
        model=ThinkRequest,
        handler=lambda runtime, request: runtime.think(request),
        cli_path=("think",),
        cli_args=(
            CliArg(("goal",)),
            CliArg(("--scope",), {"default": None}),
            CliArg(("--budget",), {"dest": "budget_tokens", "type": int, "default": 900}),
            CliArg(("--intent",), {"choices": [intent.value for intent in MemoryIntent]}),
            CliArg(("--provider-profile",), {"choices": [profile.value for profile in ProviderProfile], "default": ProviderProfile.GENERIC.value}),
            CliArg(("--baseline-text",)),
            CliArg(("--baseline-tokens",), {"type": int}),
            CliArg(("--hide-context-stats",), {"action": "store_false", "dest": "show_context_stats", "default": True}),
            CliArg(("--format",), {"dest": "output_format", "choices": ["json", "table"], "default": "json"}),
        ),
    ),
    CommandSpec(
        name="engram_sleep",
        description="Consolidate memories and update the living engineering wiki.",
        model=SleepRequest,
        handler=lambda runtime, request: runtime.sleep(request),
        cli_path=("sleep",),
        cli_args=(CliArg(("--scope",), {"default": None}), CliArg(("--aggressive",), {"action": "store_true", "default": False})),
    ),
    CommandSpec(
        name="engram_feedback",
        description="Record whether a recalled memory was helpful, used, ignored, or harmful.",
        model=MemoryFeedbackRequest,
        handler=lambda runtime, request: runtime.feedback_memory(request),
        cli_path=("feedback",),
        cli_args=(
            CliArg(("memory_id",)),
            CliArg(("signal",), {"choices": [signal.value for signal in MemoryFeedbackSignal]}),
            CliArg(("--scope",), {"default": None}),
            CliArg(("--actor",), {"default": "cli"}),
            CliArg(("--reason",), {"default": ""}),
            CliArg(("--session-id",), {"dest": "session_id"}),
            CliArg(("--workspace-id",), {"dest": "workspace_id"}),
            CliArg(("--trace-id",), {"dest": "trace_id"}),
        ),
    ),
    CommandSpec(
        name="engram_trace",
        description="Read an activation trace.",
        model=TraceRequest,
        handler=lambda runtime, request: _require_found(runtime.get_trace(request.trace_id), "trace", request.trace_id),
        cli_path=("trace",),
        cli_args=(CliArg(("trace_id",)),),
    ),
    CommandSpec(
        name="engram_memories",
        description="List stored memories by scope, lifecycle status, and optional type.",
        model=MemoryListRequest,
        handler=lambda runtime, request: runtime.list_memories(scope=request.scope, memory_type=request.type, status=request.status),
        cli_path=("memories",),
        cli_args=(CliArg(("--scope",), {"default": None}), CliArg(("--type",)), CliArg(("--status",), {"default": "active"})),
    ),
    CommandSpec(
        name="engram_audit",
        description="Read memory mutation audit records.",
        model=AuditRequest,
        handler=lambda runtime, request: runtime.audit(scope=request.scope, memory_id=request.memory_id),
        cli_path=("audit",),
        cli_args=(CliArg(("--scope",)), CliArg(("--memory-id",), {"dest": "memory_id"})),
    ),
    CommandSpec(
        name="engram_error_book",
        description="Read prior failures, warnings, rejected approaches, and user corrections.",
        model=ErrorBookRequest,
        handler=lambda runtime, request: runtime.error_book(request.scope, mode=request.mode),
        cli_path=("error-book",),
        cli_args=(CliArg(("--scope",), {"default": None}), CliArg(("--mode",), {"choices": ["flat", "structured"], "default": "flat"})),
    ),
    CommandSpec(
        name="engram_inspect",
        description="Inspect one memory by id, including evidence and lifecycle fields.",
        model=MemoryCommandRequest,
        handler=lambda runtime, request: _require_found(runtime.get_memory(request.memory_id), "memory", request.memory_id)
        if request.action is None
        else runtime.update_memory(
            request.memory_id,
            MemoryUpdateRequest(
                action=request.action,
                actor=request.actor,
                reason=request.reason,
                target_memory_id=request.target_memory_id,
            ),
        ),
        cli_path=("memory",),
        cli_args=(
            CliArg(("memory_id",)),
            CliArg(("--action",), {"choices": [action.value for action in MemoryMutationAction]}),
            CliArg(("--target-memory-id",), {"dest": "target_memory_id"}),
            CliArg(("--actor",), {"default": "cli"}),
            CliArg(("--reason",), {"default": ""}),
        ),
    ),
    CommandSpec(
        name="engram_lessons",
        description="Read anti-repeat Lesson Cards for prior failures and fixes.",
        model=LessonListRequest,
        handler=lambda runtime, request: runtime.list_lessons(scope=request.scope, status=request.status),
        cli_path=("lessons",),
        cli_args=(CliArg(("--scope",), {"default": None}), CliArg(("--status",), {"default": "active"})),
    ),
    CommandSpec(
        name="engram_lessons_export",
        description="Export local Lesson Cards as a portable Engram lesson pack.",
        model=LessonPackExportRequest,
        handler=lambda runtime, request: runtime.export_lesson_pack(request),
        cli_path=("lessons", "export"),
        cli_args=(CliArg(("--scope",), {"default": None}), CliArg(("--output",))),
    ),
    CommandSpec(
        name="engram_lessons_import",
        description="Import a portable Engram lesson pack into a target scope.",
        model=LessonPackImportRequest,
        handler=lambda runtime, request: runtime.import_lesson_pack(request),
        cli_path=("lessons", "import"),
        cli_args=(CliArg(("path",)), CliArg(("--scope",), {"default": None}), CliArg(("--trusted",), {"action": "store_true", "default": False})),
    ),
    CommandSpec(
        name="engram_onboard",
        description="Return a project onboarding packet from Engram experience tags.",
        model=OnboardingRequest,
        handler=lambda runtime, request: runtime.onboarding_packet(request),
        cli_path=("onboard",),
        cli_args=(
            CliArg(("--scope",), {"default": None}),
            CliArg(("--format",), {"choices": ["json", "markdown"], "default": "json"}),
            CliArg(("--limit",), {"type": int, "default": 8}),
        ),
    ),
    CommandSpec(
        name="engram_fragility",
        description="Report files with repeated failures or lessons from Engram experience tags only.",
        model=FragilityRequest,
        handler=lambda runtime, request: runtime.fragility_report(request),
        cli_path=("fragility",),
        cli_args=(CliArg(("--scope",), {"default": None}), CliArg(("--file",)), CliArg(("--limit",), {"type": int, "default": 10})),
    ),
    CommandSpec(
        name="engram_inbox",
        description="List or update pending memory review items.",
        model=InboxCommandRequest,
        handler=lambda runtime, request: runtime.update_inbox(
            request.review_id,
            MemoryReviewUpdateRequest(action=request.action, actor=request.actor, reason=request.reason),
        )
        if request.review_id and request.action
        else runtime.list_inbox(scope=request.scope, status=request.status),
        cli_path=("inbox",),
        cli_args=(
            CliArg(("--scope",), {"default": None}),
            CliArg(("--status",), {"default": "pending"}),
            CliArg(("--id",), {"dest": "review_id"}),
            CliArg(("--action",), {"choices": [action.value for action in MemoryReviewAction]}),
            CliArg(("--actor",), {"default": "cli"}),
            CliArg(("--reason",), {"default": ""}),
        ),
    ),
    CommandSpec(
        name="engram_eval_summary",
        description="Run the local memory replay/eval summary for a scope.",
        model=EvalRunRequest,
        handler=lambda runtime, request: runtime.run_eval(request),
        cli_path=("eval", "run"),
        cli_args=(CliArg(("--scope",), {"default": None}), CliArg(("--name",), {"default": "default"}), CliArg(("--fixture",), {"dest": "name"})),
    ),
    CommandSpec(
        name="engram_benchmark",
        description="Run a local benchmark against a temporary memory store.",
        model=BenchmarkRunRequest,
        handler=lambda runtime, request: runtime.run_benchmark(request),
        cli_path=("benchmark", "run"),
        cli_args=(CliArg(("--size",), {"type": int, "default": 10_000, "choices": [10_000, 50_000, 100_000]}), CliArg(("--scope",), {"default": "bench"})),
    ),
    CommandSpec(
        name="engram_bench_anti_repeat",
        description="Run Engram's proof-governed anti-repeat benchmark from JSON/JSONL scenarios.",
        model=BenchmarkAntiRepeatRequest,
        handler=_run_anti_repeat_benchmark,
        cli_path=("bench", "anti-repeat"),
        cli_args=(
            CliArg(("--dataset",), {"required": True}),
            CliArg(("--output",)),
            CliArg(("--budget",), {"dest": "budget_tokens", "type": int, "default": 1400}),
        ),
        mcp=False,
    ),
    CommandSpec(
        name="engram_bench_longmemeval",
        description="Run a LongMemEval-style retrieval benchmark adapter.",
        model=BenchmarkLongMemEvalRequest,
        handler=_run_longmemeval_benchmark,
        cli_path=("bench", "longmemeval"),
        cli_args=(
            CliArg(("--data",), {"required": True}),
            CliArg(("--output",)),
            CliArg(("--limit",), {"type": int}),
            CliArg(("--budget",), {"dest": "budget_tokens", "type": int, "default": 1400}),
        ),
        mcp=False,
    ),
    CommandSpec(
        name="engram_bench_compare",
        description="Run anti-repeat benchmark comparison across Engram and local baselines.",
        model=BenchmarkCompareRequest,
        handler=_run_compare_benchmark,
        cli_path=("bench", "compare"),
        cli_args=(
            CliArg(("--system",), {"default": "all"}),
            CliArg(("--dataset",), {"required": True}),
            CliArg(("--output",)),
            CliArg(("--budget",), {"dest": "budget_tokens", "type": int, "default": 1400}),
            CliArg(("--adapter-name",)),
            CliArg(("--adapter-command",)),
            CliArg(("--adapter-config",), {"type": json.loads, "default": {}}),
            CliArg(("--adapter-timeout",), {"dest": "adapter_timeout_seconds", "type": int, "default": 30}),
        ),
        mcp=False,
    ),
    CommandSpec(
        name="engram_setup",
        description="Return setup commands and config files for agents.",
        model=SetupRequest,
        handler=lambda runtime, request: runtime.setup_plan(request),
        cli_path=("setup",),
        cli_args=(
            CliArg(("agent",), {"nargs": "?", "default": "all", "choices": ["all", "claude", "codex", "opencode", "cline"]}),
            CliArg(("--apply",), {"action": "store_false", "dest": "dry_run", "default": True}),
            CliArg(("--policy",), {"dest": "policy_mode", "choices": [mode.value for mode in MemoryPolicyMode], "default": MemoryPolicyMode.ASSIST.value}),
            CliArg(("--target-dir",), {"dest": "target_dir"}),
        ),
    ),
    CommandSpec(
        name="engram_integrity",
        description="Verify local memory store integrity, including FTS drift and orphan records.",
        model=OptionalScopeRequest,
        handler=lambda runtime, request: runtime.verify_integrity(request.scope),
        cli_path=("integrity", "verify"),
        cli_args=(CliArg(("--scope",)),),
    ),
    CommandSpec(
        name="engram_fts_rebuild",
        description="Rebuild active-memory full-text-search rows.",
        model=OptionalScopeRequest,
        handler=lambda runtime, request: runtime.rebuild_fts(request.scope),
        cli_path=("fts", "rebuild"),
        cli_args=(CliArg(("--scope",)),),
        mcp=False,
    ),
    CommandSpec(
        name="engram_embeddings_rebuild",
        description="Rebuild memory embeddings for the configured embedding provider.",
        model=OptionalScopeRequest,
        handler=lambda runtime, request: runtime.rebuild_embeddings(request.scope),
        cli_path=("embeddings", "rebuild"),
        cli_args=(CliArg(("--scope",)),),
        mcp=False,
    ),
    CommandSpec(
        name="engram_start",
        description="Start an engineering work session.",
        model=WorkStartRequest,
        handler=lambda runtime, request: runtime.start_work(request),
        cli_path=("work", "start"),
        cli_args=(CliArg(("goal",)), CliArg(("--scope",), {"default": None}), CliArg(("--agent",), {"default": "cli"})),
    ),
    CommandSpec(
        name="engram_record",
        description="Record an engineering event: decision, failure, command, test, correction, or note.",
        model=WorkEventRequest,
        handler=lambda runtime, request: runtime.record_work_event(request),
        cli_path=("work", "record"),
        cli_args=(
            CliArg(("session_id",)),
            CliArg(("kind",), {"choices": [kind.value for kind in WorkEventKind]}),
            CliArg(("content",)),
            CliArg(("--file",), {"dest": "files", "action": "append", "default": []}),
            CliArg(("--symbol",), {"dest": "symbols", "action": "append", "default": []}),
            CliArg(("--command",), {"dest": "commands", "action": "append", "default": []}),
            CliArg(("--test",), {"dest": "tests", "action": "append", "default": []}),
        ),
    ),
    CommandSpec(
        name="engram_prepare",
        description="Prepare an engineering working-memory packet before coding-agent work.",
        model=WorkPrepareRequest,
        handler=lambda runtime, request: runtime.prepare_work(request),
        cli_path=("work", "prepare"),
        cli_args=(
            CliArg(("goal",)),
            CliArg(("--scope",), {"default": None}),
            CliArg(("--session-id",), {"dest": "session_id"}),
            CliArg(("--file",), {"dest": "files", "action": "append", "default": []}),
            CliArg(("--symbol",), {"dest": "symbols", "action": "append", "default": []}),
            CliArg(("--budget",), {"dest": "budget_tokens", "type": int, "default": 1200}),
            CliArg(("--intent",), {"choices": [intent.value for intent in MemoryIntent]}),
            CliArg(("--provider-profile",), {"choices": [profile.value for profile in ProviderProfile], "default": ProviderProfile.GENERIC.value}),
            CliArg(("--baseline-text",)),
            CliArg(("--baseline-tokens",), {"type": int}),
            CliArg(("--hide-context-stats",), {"action": "store_false", "dest": "show_context_stats", "default": True}),
            CliArg(("--format",), {"dest": "output_format", "choices": ["json", "table"], "default": "json"}),
        ),
    ),
    CommandSpec(
        name="engram_finish",
        description="Finish an engineering work session and store the outcome.",
        model=WorkFinishRequest,
        handler=lambda runtime, request: runtime.finish_work(request),
        cli_path=("work", "finish"),
        cli_args=(
            CliArg(("session_id",)),
            CliArg(("outcome",)),
            CliArg(("--failed",), {"action": "store_false", "dest": "success", "default": True}),
            CliArg(("--risk",), {"dest": "remaining_risk"}),
            CliArg(("--file",), {"dest": "files", "action": "append", "default": []}),
            CliArg(("--test",), {"dest": "tests", "action": "append", "default": []}),
        ),
    ),
)


COMMAND_BY_NAME = {spec.name: spec for spec in COMMANDS}
COMMAND_BY_CLI_PATH = {spec.cli_path: spec for spec in COMMANDS if spec.cli_path}


def mcp_tools() -> list[dict[str, Any]]:
    return [
        {"name": spec.mcp_name, "description": spec.description, "inputSchema": _model_schema(spec.model)}
        for spec in COMMANDS
        if spec.mcp
    ]


def call_mcp_tool(runtime: Any, name: str, args: dict[str, Any], default_scope: str) -> Any:
    spec = COMMAND_BY_NAME.get(name)
    if spec is None or not spec.mcp:
        raise ValueError(f"unknown tool: {name}")
    return _dispatch(runtime, spec, args, default_scope)


def build_cli_parser(parser: argparse.ArgumentParser, default_scope: str) -> None:
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init").set_defaults(_engram_handler="init")
    groups: dict[str, argparse._SubParsersAction] = {}
    two_level_groups = {spec.cli_path[0] for spec in COMMANDS if spec.cli_path and len(spec.cli_path) == 2}
    top_level_defaults = {spec.cli_path[0]: spec for spec in COMMANDS if spec.cli_path and len(spec.cli_path) == 1}
    for group_name in sorted(two_level_groups):
        group_parser = sub.add_parser(group_name)
        default_spec = top_level_defaults.get(group_name)
        if default_spec:
            for arg in default_spec.cli_args:
                kwargs = dict(arg.kwargs)
                if "--scope" in arg.flags and kwargs.get("default") is None:
                    kwargs["default"] = default_scope
                group_parser.add_argument(*arg.flags, **kwargs)
            group_parser.set_defaults(_engram_handler=default_spec.name)
        groups[group_name] = group_parser.add_subparsers(dest=f"{group_name}_command", required=default_spec is None)
    for spec in COMMANDS:
        if not spec.cli_path:
            continue
        parent = sub
        if len(spec.cli_path) == 2:
            group_name = spec.cli_path[0]
            parent = groups[group_name]
            parser_for_spec = parent.add_parser(spec.cli_path[1])
        else:
            if spec.cli_path[0] in two_level_groups:
                continue
            parser_for_spec = parent.add_parser(spec.cli_path[0])
        for arg in spec.cli_args:
            kwargs = dict(arg.kwargs)
            if "--scope" in arg.flags and kwargs.get("default") is None:
                kwargs["default"] = default_scope
            parser_for_spec.add_argument(*arg.flags, **kwargs)
        parser_for_spec.set_defaults(_engram_handler=spec.name)

    release = sub.add_parser("release")
    release_sub = release.add_subparsers(dest="release_command", required=True)
    release_sub.add_parser("check").set_defaults(_engram_handler="release_check")

    replay = sub.add_parser("replay")
    replay_sub = replay.add_subparsers(dest="replay_command", required=True)
    replay_export = replay_sub.add_parser("export")
    replay_export.add_argument("--scope", default=default_scope)
    replay_export.set_defaults(_engram_handler="replay_export")
    replay_run = replay_sub.add_parser("run")
    replay_run.add_argument("path", nargs="?")
    replay_run.set_defaults(_engram_handler="replay_run")

    doctor = sub.add_parser("doctor")
    doctor.add_argument("--strict", action="store_true")
    doctor.set_defaults(_engram_handler="doctor")


def cli_payload(args: argparse.Namespace) -> dict[str, Any]:
    skip = {
        "command",
        "_engram_handler",
        "release_command",
        "replay_command",
        "eval_command",
        "benchmark_command",
        "bench_command",
        "lessons_command",
        "work_command",
        "fts_command",
        "integrity_command",
        "embeddings_command",
        "db",
        "strict",
        "version",
        "output_format",
    }
    return {key: value for key, value in vars(args).items() if key not in skip and value is not None}


def run_cli_handler(runtime: Any, args: argparse.Namespace, default_scope: str, release_script: Path) -> tuple[Any, int]:
    handler = args._engram_handler
    if handler == "init":
        return {"db": args.db, "status": "initialized"}, 0
    if handler == "doctor":
        report = runtime.doctor()
        code = 1 if args.strict and (report.get("warnings") or report.get("integrity", {}).get("status") != "ok") else 0
        return report, code
    if handler == "release_check":
        import subprocess
        import sys

        completed = subprocess.run([sys.executable, str(release_script)], text=True)
        return None, completed.returncode
    if handler == "replay_export":
        return runtime.export_replay(args.scope), 0
    if handler == "replay_run":
        import sys

        if not args.path and sys.stdin.isatty():
            raise RuntimeError("replay run requires a path or piped JSON on stdin")
        raw = sys.stdin.read() if not args.path else open(args.path, encoding="utf-8").read()
        return runtime.run_replay(json.loads(raw)), 0
    spec = COMMAND_BY_NAME[handler]
    payload = cli_payload(args)
    if spec.name == "engram_benchmark":
        from tempfile import TemporaryDirectory

        from .service import MemoryRuntime

        with TemporaryDirectory(prefix="engram-benchmark-") as tmp:
            bench_runtime = MemoryRuntime(Path(tmp) / "bench.sqlite3")
            return _dispatch(bench_runtime, spec, payload, default_scope), 0
    return _dispatch(runtime, spec, payload, default_scope), 0


def render_cli_result(value: Any, output_format: str = "json") -> str:
    if output_format == "table":
        return _table(value)
    return _json(value)
