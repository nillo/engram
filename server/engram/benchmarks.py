from __future__ import annotations

import json
import hashlib
import os
import shlex
import statistics
import subprocess
import time
from pathlib import Path
from typing import Any

from .common import now
from .models import (
    BenchmarkAntiRepeatRequest,
    BenchmarkCaseResult,
    BenchmarkCompareRequest,
    BenchmarkLongMemEvalRequest,
    BenchmarkSuiteRun,
    EvidenceClass,
    MemoryCandidate,
    MemoryIntent,
    MemoryType,
    ThinkRequest,
    WorkEventKind,
    WorkEventRequest,
    WorkFinishRequest,
    WorkPrepareRequest,
    WorkStartRequest,
)
from .version import __version__


def run_anti_repeat_benchmark(runtime: Any, request: BenchmarkAntiRepeatRequest) -> BenchmarkSuiteRun:
    dataset_path = Path(request.dataset)
    cases = _load_jsonl_or_json(dataset_path)
    _validate_anti_repeat_cases(cases, dataset_path)
    suite = _run_anti_repeat_system(runtime, cases, request.budget_tokens, "engram", "anti-repeat")
    suite.config |= _base_config(dataset_path, request.budget_tokens)
    suite.report_md = _report_markdown(suite)
    _write_report(request.output, suite)
    return suite


def _run_anti_repeat_system(
    runtime: Any,
    cases: list[dict[str, Any]],
    budget_tokens: int,
    system: str,
    name: str,
) -> BenchmarkSuiteRun:
    packets: list[dict[str, Any]] = []
    latencies: list[float] = []
    for index, case in enumerate(cases):
        scenario_id = str(case.get("scenario_id") or f"scenario-{index + 1}")
        scope = str(case.get("scope") or f"bench/anti-repeat/{scenario_id}")
        started = time.perf_counter()
        if system == "engram":
            _seed_anti_repeat_case(runtime, scope, case)
            context = runtime.prepare_work(
                WorkPrepareRequest(
                    scope=scope,
                    goal=str(case["session_2_prompt"]),
                    files=[str(item) for item in case.get("expected_files", [])],
                    budget_tokens=budget_tokens,
                    intent=MemoryIntent.FULL,
                    baseline_text="\n".join(_case_event_text(case)),
                )
            )
            packet = context.workspace.context_packet
            trace_id: str | None = context.workspace.trace_id
            selected_memory_ids = [item.memory.id for item in context.workspace.memories]
            details = {"context_stats": context.workspace.context_stats.model_dump(mode="json") if context.workspace.context_stats else None}
        elif system == "full-history":
            packet = _full_history_packet(case)
            trace_id = None
            selected_memory_ids = []
            details = {}
        elif system == "no-memory":
            packet = f"# Goal\n{case['session_2_prompt']}\n"
            trace_id = None
            selected_memory_ids = []
            details = {}
        else:
            raise ValueError(f"unsupported benchmark system: {system}")
        latencies.append(time.perf_counter() - started)
        packets.append(
            {
                "scenario_id": scenario_id,
                "packet": packet,
                "trace_id": trace_id,
                "selected_memory_ids": selected_memory_ids,
                "details": details,
            }
        )
    return _score_anti_repeat_packets(runtime, cases, packets, latencies, budget_tokens, system, name)


def _score_anti_repeat_packets(
    runtime: Any,
    cases: list[dict[str, Any]],
    packets: list[dict[str, Any]],
    latencies: list[float],
    budget_tokens: int,
    system: str,
    name: str,
) -> BenchmarkSuiteRun:
    by_id = {str(packet["scenario_id"]): packet for packet in packets}
    missing = []
    results: list[BenchmarkCaseResult] = []
    token_savings: list[float] = []
    for index, case in enumerate(cases):
        scenario_id = str(case.get("scenario_id") or f"scenario-{index + 1}")
        packet_data = by_id.get(scenario_id)
        if packet_data is None:
            missing.append(scenario_id)
            continue
        packet = str(packet_data.get("packet") or "")
        expected = [str(item) for item in case.get("expected_recalled_phrases", [])]
        forbidden = [str(item) for item in case.get("forbidden_recalled_phrases", [])]
        expected_files = [str(item) for item in case.get("expected_files", [])]
        expected_tests = [str(item) for item in case.get("expected_tests", [])]
        expected_lesson = case.get("expected_lesson_fields", {}) or {}
        metrics = {
            "lesson_recall": _bool_metric("# Lessons" in packet) if system == "engram" else 0.0,
            "expected_phrase_recall": _fraction(expected, lambda phrase: phrase in packet),
            "forbidden_suppression": _fraction(forbidden, lambda phrase: phrase not in packet, empty=1.0),
            "proof_test_recall": _fraction(expected_tests, lambda test: test in packet, empty=1.0),
            "source_tag_recall": _fraction(expected_files, lambda file: file in packet, empty=1.0),
            "rejected_approach_recall": _bool_metric("rejected approach" in packet.lower() or "do not repeat" in packet.lower()),
            "lesson_field_recall": _fraction([str(value) for value in expected_lesson.values() if value], lambda value: value in packet, empty=1.0),
        }
        if system not in {"full-history", "no-memory"}:
            metrics["lesson_recall"] = max(metrics["lesson_recall"], metrics["lesson_field_recall"])
        metrics["anti_repeat_score"] = (
            metrics["lesson_recall"] * 0.30
            + metrics["forbidden_suppression"] * 0.25
            + metrics["proof_test_recall"] * 0.15
            + metrics["rejected_approach_recall"] * 0.10
            + metrics["expected_phrase_recall"] * 0.10
            + metrics["source_tag_recall"] * 0.10
        )
        raw_history = "\n".join(_case_event_text(case))
        stats = runtime.context_meter.stats(
            packet,
            budget_tokens=budget_tokens,
            selected_memory_count=len(packet_data.get("selected_memory_ids", [])),
            candidate_count=len(packet_data.get("selected_memory_ids", [])),
            baseline_text=raw_history,
        )
        raw_tokens = stats.baseline_tokens_estimated or max(1, runtime._estimate_tokens(raw_history))
        packet_tokens = stats.packet_tokens_estimated
        metrics["context_savings_vs_full_history"] = max(0.0, (stats.estimated_context_savings_percent or 0.0) / 100.0)
        token_savings.append(metrics["context_savings_vs_full_history"])
        passed = (
            metrics["lesson_recall"] >= 1
            and metrics["expected_phrase_recall"] >= 1
            and metrics["forbidden_suppression"] >= 1
            and metrics["proof_test_recall"] >= 1
        )
        results.append(
            BenchmarkCaseResult(
                scenario_id=scenario_id,
                passed=passed,
                metrics=metrics,
                details={
                    "trace_id": packet_data.get("trace_id"),
                    "selected_memory_ids": [str(item) for item in packet_data.get("selected_memory_ids", [])],
                    "system": system,
                    "packet_tokens": packet_tokens,
                    "raw_history_tokens": raw_tokens,
                    "token_estimation_source": stats.token_estimation_source.value,
                    "savings_confidence": stats.savings_confidence.value,
                    **dict(packet_data.get("details") or {}),
                },
            )
        )
    if missing:
        raise ValueError(f"adapter {system} did not return packets for scenario(s): {', '.join(missing)}")
    suite = _suite(
        name=name,
        system=system,
        cases=results,
        metrics={
            "pass_rate": _average([_bool_metric(result.passed) for result in results]),
            "lesson_recall_rate": _average([result.metrics["lesson_recall"] for result in results]),
            "expected_phrase_recall_rate": _average([result.metrics["expected_phrase_recall"] for result in results]),
            "anti_repeat_rate": _average([result.metrics["forbidden_suppression"] for result in results]),
            "proof_test_recall_rate": _average([result.metrics["proof_test_recall"] for result in results]),
            "rejected_approach_recall_rate": _average([result.metrics["rejected_approach_recall"] for result in results]),
            "lesson_field_recall_rate": _average([result.metrics["lesson_field_recall"] for result in results]),
            "source_tag_recall_rate": _average([result.metrics["source_tag_recall"] for result in results]),
            "context_savings_vs_full_history": _average(token_savings),
            "latency_p50_ms": _percentile_ms(latencies, 0.50),
            "latency_p95_ms": _percentile_ms(latencies, 0.95),
            "engram_anti_repeat_score": _average([result.metrics["anti_repeat_score"] for result in results]),
        },
        config={"created_at": now()},
    )
    return suite


def _run_external_adapter_system(
    runtime: Any,
    cases: list[dict[str, Any]],
    request: BenchmarkCompareRequest,
) -> BenchmarkSuiteRun:
    if not request.adapter_command:
        raise ValueError("--adapter-command is required when --system includes external")
    adapter_name = request.adapter_name or "external"
    payload = {
        "schema_version": 1,
        "benchmark": "anti-repeat",
        "cases": cases,
        "budget_tokens": request.budget_tokens,
        "adapter_config": request.adapter_config,
    }
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            shlex.split(request.adapter_command),
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=request.adapter_timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"external adapter timed out after {request.adapter_timeout_seconds}s: {request.adapter_command}") from exc
    except OSError as exc:
        raise ValueError(f"external adapter could not start: {request.adapter_command}: {exc}") from exc
    if completed.returncode != 0:
        stderr = completed.stderr.strip()
        raise ValueError(f"external adapter exited {completed.returncode}: {stderr or request.adapter_command}")
    try:
        data = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(f"external adapter returned invalid JSON: {exc}") from exc
    if int(data.get("schema_version", 0)) != 1:
        raise ValueError("external adapter response must include schema_version=1")
    raw_packets = data.get("case_packets")
    if not isinstance(raw_packets, list):
        raise ValueError("external adapter response must include case_packets list")
    packets = []
    seen: set[str] = set()
    for packet in raw_packets:
        if not isinstance(packet, dict) or "scenario_id" not in packet or "packet" not in packet:
            raise ValueError("each external adapter case_packet needs scenario_id and packet")
        scenario_id = str(packet["scenario_id"])
        if scenario_id in seen:
            raise ValueError(f"external adapter returned duplicate scenario_id: {scenario_id}")
        seen.add(scenario_id)
        packets.append(
            {
                "scenario_id": scenario_id,
                "packet": str(packet["packet"]),
                "trace_id": packet.get("trace_id"),
                "selected_memory_ids": [str(item) for item in packet.get("selected_memory_ids", [])],
                "details": {"adapter_name": adapter_name, **dict(packet.get("details") or {})},
            }
        )
    latency = time.perf_counter() - started
    suite = _score_anti_repeat_packets(runtime, cases, packets, [latency], request.budget_tokens, adapter_name, "anti-repeat-compare")
    suite.config["adapter_protocol"] = "subprocess-v1"
    suite.config["adapter_command"] = request.adapter_command
    return suite


def _run_mem0_adapter_system(
    runtime: Any,
    cases: list[dict[str, Any]],
    request: BenchmarkCompareRequest,
) -> BenchmarkSuiteRun:
    client = _make_mem0_client(request.adapter_config)
    adapter_name = request.adapter_name or "mem0"
    packets: list[dict[str, Any]] = []
    latencies: list[float] = []
    for index, case in enumerate(cases):
        scenario_id = str(case.get("scenario_id") or f"scenario-{index + 1}")
        user_id = str(request.adapter_config.get("user_id") or f"engram-bench-{scenario_id}")
        for text in _case_event_text(case):
            _mem0_add(client, text, user_id, {"scenario_id": scenario_id, "benchmark": "anti-repeat"})
        started = time.perf_counter()
        results = _mem0_search(client, str(case["session_2_prompt"]), user_id, limit=12)
        latencies.append(time.perf_counter() - started)
        packet = "# Mem0 Adapter\n" + "\n".join(f"- {item}" for item in results) + "\n"
        packets.append(
            {
                "scenario_id": scenario_id,
                "packet": packet,
                "trace_id": None,
                "selected_memory_ids": [],
                "details": {"adapter_name": adapter_name, "retrieved": len(results)},
            }
        )
    suite = _score_anti_repeat_packets(runtime, cases, packets, latencies, request.budget_tokens, adapter_name, "anti-repeat-compare")
    suite.config["adapter_protocol"] = "mem0-python"
    return suite


def _make_mem0_client(config: dict[str, Any]) -> Any:
    try:
        from mem0 import Memory, MemoryClient  # type: ignore
    except ImportError as exc:
        raise ValueError("Mem0 adapter requires the optional mem0 package. Install mem0ai and rerun with --system mem0.") from exc
    api_key = config.get("api_key") or os.getenv("MEM0_API_KEY")
    if api_key:
        return MemoryClient(api_key=api_key)
    if config:
        try:
            return Memory.from_config(config)
        except Exception:
            pass
    return Memory()


def _mem0_add(client: Any, text: str, user_id: str, metadata: dict[str, Any]) -> None:
    attempts = (
        lambda: client.add(text, user_id=user_id, metadata=metadata, infer=False),
        lambda: client.add(messages=[{"role": "user", "content": text}], user_id=user_id, metadata=metadata, infer=False),
        lambda: client.add(text, user_id=user_id, metadata=metadata),
        lambda: client.add(messages=[{"role": "user", "content": text}], user_id=user_id, metadata=metadata),
        lambda: client.add(text, user_id=user_id),
        lambda: client.add(text),
    )
    last_error: Exception | None = None
    for attempt in attempts:
        try:
            attempt()
            return
        except Exception as exc:
            last_error = exc
    raise ValueError(f"Mem0 add failed: {last_error}") from last_error


def _mem0_search(client: Any, query: str, user_id: str, limit: int) -> list[str]:
    attempts = (
        lambda: client.search(query, filters={"user_id": user_id}, top_k=limit),
        lambda: client.search(query, user_id=user_id, limit=limit),
        lambda: client.search(query, user_id=user_id),
        lambda: client.search(query),
    )
    last_error: Exception | None = None
    for attempt in attempts:
        try:
            return _normalize_mem0_results(attempt())[:limit]
        except Exception as exc:
            last_error = exc
    raise ValueError(f"Mem0 search failed: {last_error}") from last_error


def _normalize_mem0_results(raw: Any) -> list[str]:
    if isinstance(raw, dict):
        for key in ("results", "memories", "data"):
            if isinstance(raw.get(key), list):
                raw = raw[key]
                break
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            for key in ("memory", "text", "content", "summary"):
                if item.get(key):
                    out.append(str(item[key]))
                    break
        else:
            out.append(str(item))
    return out


def run_longmemeval_benchmark(runtime: Any, request: BenchmarkLongMemEvalRequest) -> BenchmarkSuiteRun:
    data_path = Path(request.data)
    cases = _load_jsonl_or_json(data_path)
    _validate_longmem_cases(cases, data_path)
    if request.limit:
        cases = cases[: request.limit]
    results: list[BenchmarkCaseResult] = []
    latencies: list[float] = []
    token_savings: list[float] = []
    for index, case in enumerate(cases):
        scenario_id = str(case.get("question_id") or case.get("id") or f"longmem-{index + 1}")
        scope = f"bench/longmemeval/{scenario_id}"
        answer_ids = {str(item) for item in case.get("answer_session_ids", [])}
        has_answer = bool(case.get("has_answer", bool(answer_ids)))
        full_history_tokens = _seed_longmem_case(runtime, scope, case)
        started = time.perf_counter()
        workspace = runtime.think(
            ThinkRequest(
                scope=scope,
                goal=str(case.get("question") or case.get("query") or ""),
                budget_tokens=request.budget_tokens,
                intent=MemoryIntent.FULL,
            )
        )
        latencies.append(time.perf_counter() - started)
        selected_session_ids = [
            str(item.memory.metadata.get("benchmark_session_id"))
            for item in workspace.memories
            if item.memory.metadata.get("benchmark_session_id") is not None
        ]
        first_hit_rank = _first_hit_rank(selected_session_ids, answer_ids)
        selected_set = set(selected_session_ids)
        packet_tokens = runtime._estimate_tokens(workspace.context_packet)
        metrics = {
            "recall_at_1": _bool_metric(first_hit_rank is not None and first_hit_rank <= 1),
            "recall_at_5": _bool_metric(first_hit_rank is not None and first_hit_rank <= 5),
            "recall_at_10": _bool_metric(first_hit_rank is not None and first_hit_rank <= 10),
            "mrr": 0.0 if first_hit_rank is None else 1 / first_hit_rank,
            "precision_at_k": (len(selected_set & answer_ids) / len(selected_set)) if selected_set else (1.0 if not has_answer else 0.0),
            "abstention_accuracy": _bool_metric((not has_answer and not selected_set) or has_answer),
            "knowledge_update_accuracy": _bool_metric(first_hit_rank is not None)
            if "update" in str(case.get("question_type", "")).lower()
            else 1.0,
            "context_savings_vs_full_history": max(0.0, 1 - (packet_tokens / max(1, full_history_tokens))),
        }
        token_savings.append(metrics["context_savings_vs_full_history"])
        results.append(
            BenchmarkCaseResult(
                scenario_id=scenario_id,
                passed=(metrics["recall_at_5"] >= 1) if has_answer else metrics["abstention_accuracy"] >= 1,
                metrics=metrics,
                details={
                    "trace_id": workspace.trace_id,
                    "answer_session_ids": sorted(answer_ids),
                    "selected_session_ids": selected_session_ids,
                    "packet_tokens": packet_tokens,
                    "full_history_tokens": full_history_tokens,
                },
            )
        )
    suite = _suite(
        name="longmemeval-retrieval",
        cases=results,
        metrics={
            "pass_rate": _average([_bool_metric(result.passed) for result in results]),
            "recall_at_1": _average([result.metrics["recall_at_1"] for result in results]),
            "recall_at_5": _average([result.metrics["recall_at_5"] for result in results]),
            "recall_at_10": _average([result.metrics["recall_at_10"] for result in results]),
            "mrr": _average([result.metrics["mrr"] for result in results]),
            "precision_at_k": _average([result.metrics["precision_at_k"] for result in results]),
            "abstention_accuracy": _average([result.metrics["abstention_accuracy"] for result in results]),
            "knowledge_update_accuracy": _average([result.metrics["knowledge_update_accuracy"] for result in results]),
            "context_savings_vs_full_history": _average(token_savings),
            "latency_p50_ms": _percentile_ms(latencies, 0.50),
            "latency_p95_ms": _percentile_ms(latencies, 0.95),
        },
        config=_base_config(data_path, request.budget_tokens) | {"limit": request.limit, "created_at": now()},
    )
    _write_report(request.output, suite)
    return suite


def run_compare_benchmark(runtime: Any, request: BenchmarkCompareRequest) -> BenchmarkSuiteRun:
    dataset_path = Path(request.dataset)
    cases = _load_jsonl_or_json(dataset_path)
    _validate_anti_repeat_cases(cases, dataset_path)
    systems = _compare_systems(request.system)
    suites = [_run_compare_system(runtime, cases, request, system) for system in systems]
    case_results = [
        result.model_copy(update={"scenario_id": f"{suite.system}:{result.scenario_id}"})
        for suite in suites
        for result in suite.case_results
    ]
    metrics: dict[str, float] = {}
    for suite in suites:
        for key, value in suite.metrics.items():
            metrics[f"{suite.system}.{key}"] = value
    if "engram.engram_anti_repeat_score" in metrics and "full-history.engram_anti_repeat_score" in metrics:
        metrics["engram_vs_full_history_delta"] = metrics["engram.engram_anti_repeat_score"] - metrics["full-history.engram_anti_repeat_score"]
    if "engram.engram_anti_repeat_score" in metrics and "no-memory.engram_anti_repeat_score" in metrics:
        metrics["engram_vs_no_memory_delta"] = metrics["engram.engram_anti_repeat_score"] - metrics["no-memory.engram_anti_repeat_score"]
    suite = _suite(
        name="anti-repeat-compare",
        system=",".join(systems),
        cases=case_results,
        metrics=metrics,
        config=_base_config(dataset_path, request.budget_tokens) | {"systems": systems, "created_at": now()},
    )
    _write_report(request.output, suite)
    return suite


def _run_compare_system(runtime: Any, cases: list[dict[str, Any]], request: BenchmarkCompareRequest, system: str) -> BenchmarkSuiteRun:
    if system in {"engram", "full-history", "no-memory"}:
        return _run_anti_repeat_system(runtime, cases, request.budget_tokens, system, "anti-repeat-compare")
    if system == "mem0":
        return _run_mem0_adapter_system(runtime, cases, request)
    if system == "external":
        return _run_external_adapter_system(runtime, cases, request)
    raise ValueError(f"unsupported benchmark system: {system}")


def _seed_anti_repeat_case(runtime: Any, scope: str, case: dict[str, Any]) -> None:
    session = runtime.start_work(WorkStartRequest(scope=scope, goal=str(case.get("session_1_goal") or case["session_2_prompt"]), agent="benchmark"))
    for event in case.get("session_1_events", []):
        kind = WorkEventKind(str(event["kind"]))
        runtime.record_work_event(
            WorkEventRequest(
                session_id=session.session_id,
                kind=kind,
                content=str(event["content"]),
                files=[str(item) for item in event.get("files", [])],
                symbols=[str(item) for item in event.get("symbols", [])],
                commands=[str(item) for item in event.get("commands", [])],
                tests=[str(item) for item in event.get("tests", [])],
                metadata={"benchmark": True, "scenario_id": case.get("scenario_id")},
            )
        )
    runtime.finish_work(
        WorkFinishRequest(
            session_id=session.session_id,
            outcome=str(case.get("session_1_outcome") or case.get("expected_lesson_fields", {}).get("fix") or "Benchmark scenario completed."),
            success=True,
            files=[str(item) for item in case.get("expected_files", [])],
            tests=[str(item) for item in case.get("expected_tests", [])],
            metadata={"benchmark": True, "scenario_id": case.get("scenario_id")},
        )
    )
    for text in case.get("decoy_memories", []):
        runtime._insert_memory(
            MemoryCandidate(
                type=MemoryType.FACT,
                content=str(text),
                confidence=0.9,
                importance=0.5,
                metadata={"benchmark": True, "eval_decoy": True, "scenario_id": case.get("scenario_id")},
            ),
            scope,
            None,
            forced_evidence=EvidenceClass.SYSTEM_CONFIG,
        )
    runtime.drain_link_tasks()


def _seed_longmem_case(runtime: Any, scope: str, case: dict[str, Any]) -> int:
    sessions = case.get("haystack_sessions") or case.get("sessions") or case.get("haystack") or []
    raw_texts: list[str] = []
    for index, session in enumerate(sessions):
        if isinstance(session, str):
            session_id = f"session-{index + 1}"
            text = session
        else:
            session_id = str(session.get("session_id") or session.get("id") or f"session-{index + 1}")
            text = _session_text(session)
        raw_texts.append(text)
        runtime._insert_memory(
            MemoryCandidate(
                type=MemoryType.FACT,
                content=text,
                confidence=0.9,
                importance=0.7,
                metadata={"benchmark": True, "benchmark_session_id": session_id},
            ),
            scope,
            None,
            forced_evidence=EvidenceClass.SYSTEM_CONFIG,
        )
    runtime.drain_link_tasks()
    return runtime._estimate_tokens("\n".join(raw_texts))


def _session_text(session: dict[str, Any]) -> str:
    if text := session.get("text") or session.get("content"):
        return str(text)
    messages = session.get("messages") or []
    parts = []
    for message in messages:
        if isinstance(message, str):
            parts.append(message)
        else:
            role = message.get("role") or message.get("speaker") or "speaker"
            parts.append(f"{role}: {message.get('content') or message.get('text') or ''}")
    return "\n".join(parts)


def _load_jsonl_or_json(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise ValueError(f"benchmark dataset not found: {path}")
    if path.is_dir():
        cases: list[dict[str, Any]] = []
        for child in sorted(path.glob("*.jsonl")) + sorted(path.glob("*.json")):
            cases.extend(_load_jsonl_or_json(child))
        if not cases:
            raise ValueError(f"benchmark dataset directory has no JSON/JSONL cases: {path}")
        return cases
    raw = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        cases = [json.loads(line) for line in raw.splitlines() if line.strip()]
        if not cases:
            raise ValueError(f"benchmark dataset is empty: {path}")
        return cases
    data = json.loads(raw)
    if isinstance(data, list):
        cases = [dict(item) for item in data]
        if not cases:
            raise ValueError(f"benchmark dataset is empty: {path}")
        return cases
    for key in ("cases", "data", "examples"):
        if isinstance(data.get(key), list):
            cases = [dict(item) for item in data[key]]
            if not cases:
                raise ValueError(f"benchmark dataset is empty: {path}")
            return cases
    return [dict(data)]


def _validate_anti_repeat_cases(cases: list[dict[str, Any]], path: Path) -> None:
    for index, case in enumerate(cases, start=1):
        label = case.get("scenario_id") or f"case {index}"
        for field in ("session_1_events", "session_2_prompt", "expected_recalled_phrases"):
            if field not in case:
                raise ValueError(f"{path}: {label} missing required field {field}")
        if not isinstance(case["session_1_events"], list) or not case["session_1_events"]:
            raise ValueError(f"{path}: {label} session_1_events must be a non-empty list")
        if not isinstance(case["expected_recalled_phrases"], list) or not case["expected_recalled_phrases"]:
            raise ValueError(f"{path}: {label} expected_recalled_phrases must be a non-empty list")
        for event in case["session_1_events"]:
            if "kind" not in event or "content" not in event:
                raise ValueError(f"{path}: {label} each session_1 event needs kind and content")
            WorkEventKind(str(event["kind"]))


def _validate_longmem_cases(cases: list[dict[str, Any]], path: Path) -> None:
    for index, case in enumerate(cases, start=1):
        label = case.get("question_id") or case.get("id") or f"case {index}"
        if not (case.get("question") or case.get("query")):
            raise ValueError(f"{path}: {label} missing question/query")
        sessions = case.get("haystack_sessions") or case.get("sessions") or case.get("haystack")
        if not isinstance(sessions, list) or not sessions:
            raise ValueError(f"{path}: {label} needs non-empty haystack_sessions/sessions/haystack")
        has_answer = bool(case.get("has_answer", bool(case.get("answer_session_ids", []))))
        if has_answer and not case.get("answer_session_ids"):
            raise ValueError(f"{path}: {label} has_answer=true requires answer_session_ids")


def _suite(
    name: str,
    cases: list[BenchmarkCaseResult],
    metrics: dict[str, float],
    config: dict[str, Any],
    system: str = "engram",
) -> BenchmarkSuiteRun:
    suite = BenchmarkSuiteRun(
        name=name,
        system=system,
        cases=len(cases),
        metrics={key: round(value, 6) for key, value in metrics.items()},
        case_results=cases,
        report_md="",
        config=config,
    )
    suite.report_md = _report_markdown(suite)
    return suite


def _write_report(output: str | None, suite: BenchmarkSuiteRun) -> None:
    if not output:
        return
    target = Path(output)
    target.mkdir(parents=True, exist_ok=True)
    (target / "results.json").write_text(suite.model_dump_json(indent=2), encoding="utf-8")
    (target / "report.md").write_text(suite.report_md, encoding="utf-8")


def _report_markdown(suite: BenchmarkSuiteRun) -> str:
    lines = [
        f"# Engram Benchmark: {suite.name}",
        "",
        f"- system: `{suite.system}`",
        f"- cases: `{suite.cases}`",
        f"- engram_version: `{suite.config.get('engram_version', __version__)}`",
        f"- git_commit: `{suite.config.get('git_commit', 'unknown')}`",
        f"- dataset_hash: `{suite.config.get('dataset_hash', 'unknown')}`",
        "",
        "## Metrics",
        "",
    ]
    for name, value in suite.metrics.items():
        lines.append(f"- `{name}`: `{value}`")
    lines.extend(["", "## Cases", ""])
    for result in suite.case_results:
        status = "PASS" if result.passed else "FAIL"
        lines.append(f"- `{result.scenario_id}`: {status}")
    return "\n".join(lines) + "\n"


def _case_event_text(case: dict[str, Any]) -> list[str]:
    texts = [str(case.get("session_1_goal") or ""), str(case.get("session_2_prompt") or "")]
    for event in case.get("session_1_events", []):
        texts.append(f"{event.get('kind')}: {event.get('content') or ''}")
        for key in ("files", "symbols", "commands", "tests"):
            if event.get(key):
                texts.append(f"{key}: {', '.join(str(item) for item in event[key])}")
    texts.append(str(case.get("session_1_outcome") or ""))
    return [text for text in texts if text]


def _full_history_packet(case: dict[str, Any]) -> str:
    return "# Full History Baseline\n" + "\n".join(_case_event_text(case)) + "\n"


def _compare_systems(system: str) -> list[str]:
    aliases = {
        "all": ["engram", "full-history", "no-memory"],
        "baseline": ["full-history", "no-memory"],
        "baselines": ["full-history", "no-memory"],
    }
    requested = [item.strip().lower() for item in system.split(",") if item.strip()]
    systems = aliases.get(requested[0], requested) if len(requested) == 1 else requested
    supported = {"engram", "full-history", "no-memory", "mem0", "external"}
    unknown = [item for item in systems if item not in supported]
    if unknown:
        raise ValueError(f"unsupported benchmark system(s): {', '.join(unknown)}; supported: all, engram, full-history, no-memory, mem0, external")
    return systems


def _base_config(path: Path, budget_tokens: int) -> dict[str, Any]:
    return {
        "dataset": str(path),
        "dataset_hash": _dataset_hash(path),
        "budget_tokens": budget_tokens,
        "engram_version": __version__,
        "git_commit": _git_commit(),
    }


def _dataset_hash(path: Path) -> str:
    digest = hashlib.sha256()
    if path.is_dir():
        files = sorted(child for child in path.rglob("*") if child.is_file() and child.suffix in {".json", ".jsonl"})
    else:
        files = [path]
    for file in files:
        digest.update(str(file.relative_to(path) if path.is_dir() else file.name).encode("utf-8"))
        digest.update(file.read_bytes())
    return digest.hexdigest()


def _git_commit() -> str:
    try:
        completed = subprocess.run(["git", "rev-parse", "--short", "HEAD"], text=True, capture_output=True, check=False)
    except OSError:
        return "unknown"
    return completed.stdout.strip() or "unknown"


def _fraction(items: list[str], predicate: Any, empty: float = 0.0) -> float:
    if not items:
        return empty
    return sum(1 for item in items if predicate(item)) / len(items)


def _average(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _bool_metric(value: bool) -> float:
    return 1.0 if value else 0.0


def _percentile_ms(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return round(values[0] * 1000, 3)
    return round(statistics.quantiles(values, n=100)[max(0, min(99, int(percentile * 100) - 1))] * 1000, 3)


def _first_hit_rank(selected: list[str], answer_ids: set[str]) -> int | None:
    for index, session_id in enumerate(selected, start=1):
        if session_id in answer_ids:
            return index
    return None
