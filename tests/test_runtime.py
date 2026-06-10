from __future__ import annotations

import json
import sys
import threading
import time
import types
from datetime import UTC, datetime, timedelta

from engram.benchmarks import run_anti_repeat_benchmark, run_compare_benchmark, run_longmemeval_benchmark
from engram.context import RuntimeContext
from engram.cli import main as cli_main
from engram.embedding import HashEmbedding
from engram.models import (
    BenchmarkAntiRepeatRequest,
    BenchmarkCompareRequest,
    BenchmarkLongMemEvalRequest,
    EventKind,
    EvidenceClass,
    EvalRunRequest,
    FragilityRequest,
    LessonPackExportRequest,
    LessonPackImportRequest,
    LifecycleState,
    MemoryCandidate,
    MemoryFeedbackRequest,
    MemoryFeedbackSignal,
    MemoryIntent,
    MemoryMutationAction,
    MemoryReviewAction,
    MemoryReviewUpdateRequest,
    MemoryUpdateRequest,
    MemoryType,
    ObservedEvent,
    OnboardingRequest,
    ProviderProfile,
    SavingsConfidence,
    SetupRequest,
    SleepRequest,
    ThinkRequest,
    WorkEventKind,
    WorkEventRequest,
    WorkFinishRequest,
    WorkPrepareRequest,
    WorkStartRequest,
)
from engram.hook_adapter import HookAdapter
from engram.mcp_server import McpServer
from engram.runtime_api import RuntimeApiService
from engram.service import MemoryRuntime
from engram.tool_registry import COMMANDS, cli_payload, render_context_stats_table


def runtime() -> MemoryRuntime:
    return MemoryRuntime(":memory:")


class FakeSemanticEmbedder:
    provider = "fake-semantic"
    model = "unit-synonyms"
    dimensions = 3

    def embed(self, text: str) -> list[float]:
        lowered = text.lower()
        if any(term in lowered for term in ["car", "auto", "automobile", "vehicle"]):
            return [1.0, 0.0, 0.0]
        if any(term in lowered for term in ["cache", "redis"]):
            return [0.0, 1.0, 0.0]
        return [0.0, 0.0, 1.0]


class SlowLinkWorker:
    def infer_link_type(self, new: str, old: str) -> str | None:
        time.sleep(0.2)
        return None


def call_mcp(server: McpServer, name: str, arguments: dict[str, object]) -> dict[str, object] | list[object]:
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert response is not None
    assert "error" not in response
    return json.loads(response["result"]["content"][0]["text"])


def test_cli_version_flag(monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["engram", "--version"])

    try:
        cli_main()
    except SystemExit as exc:
        assert exc.code == 0

    assert "engram 0.11.0" in capsys.readouterr().out


def test_runtime_is_split_into_focused_services() -> None:
    from pathlib import Path

    service_lines = Path("server/engram/service.py").read_text(encoding="utf-8").splitlines()

    assert len(service_lines) < 80
    assert Path("server/engram/recall_service.py").exists()
    assert Path("server/engram/lifecycle_service.py").exists()
    assert Path("server/engram/storage_service.py").exists()


def test_release_gate_rejects_local_state_in_artifacts(tmp_path) -> None:
    import importlib.util
    import tarfile
    import zipfile
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("release_gate", Path("scripts/release_gate.py"))
    assert spec is not None and spec.loader is not None
    release_gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release_gate)

    clean = tmp_path / "clean.whl"
    with zipfile.ZipFile(clean, "w") as archive:
        archive.writestr("engram/service.py", "pass\n")

    release_gate.assert_artifact_clean(clean)

    dirty = tmp_path / "dirty.tgz"
    leaked = tmp_path / "engram.sqlite3"
    leaked.write_text("sqlite", encoding="utf-8")
    with tarfile.open(dirty, "w:gz") as archive:
        archive.add(leaked, arcname="package/.engram/engram.sqlite3")

    try:
        release_gate.assert_artifact_clean(dirty)
    except RuntimeError as exc:
        assert "forbidden production files" in str(exc)
    else:
        raise AssertionError("artifact content check should reject local state")


def test_hook_sessions_are_stored_in_sqlite(tmp_path) -> None:
    db = tmp_path / "engram.sqlite3"
    adapter = HookAdapter(db, emit_context=False)

    assert adapter.run("UserPromptSubmit", "claude-code", {"session_id": "hook-db", "cwd": str(tmp_path), "prompt": "Fix hooks"}) == 0

    runtime = MemoryRuntime(db)
    rows = runtime.db.query("SELECT session_key, session_id FROM hook_sessions WHERE session_key = ?", ("hook-db",))
    assert rows
    assert rows[0]["session_id"].startswith("ses_")
    assert not (tmp_path / ".engram" / "hook_sessions.json").exists()


def test_stress_gate_harness_runs_small_profile(tmp_path) -> None:
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("stress_gate", Path("scripts/stress_gate.py"))
    assert spec is not None and spec.loader is not None
    stress_gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stress_gate)

    report = stress_gate.run_stress_gate(
        tmp_path / "stress.sqlite3",
        size=40,
        drift_cycles=3,
        hook_workers=2,
        hook_sessions=4,
        sleep_cycles=3,
        max_think_seconds=5.0,
    )

    assert report["integrity"]["status"] == "ok"
    assert report["bulk"]["size"] == 40
    assert report["hooks"]["hook_session_rows"] >= 4
    assert report["drift"]["cycles"] == 3
    assert report["sleep"]["cycles"] == 3


def test_runtime_uses_explicit_services_not_mixin_inheritance() -> None:
    mem = runtime()

    assert not issubclass(MemoryRuntime, RuntimeApiService)
    assert isinstance(mem.context, RuntimeContext)
    assert {"runtime", "storage", "recall", "lifecycle", "lesson", "setup", "replay", "utility"} <= set(mem.services)
    assert mem._method_services["observe"] is mem.services["runtime"]
    assert mem._method_services["_insert_memory"] is mem.services["storage"]


def test_mcp_default_scope_is_current_project(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    server = McpServer()

    observed = call_mcp(
        server,
        "engram_observe",
        {"content": "Decision: project-aware MCP defaults should use the current project scope."},
    )
    assert observed["memories"][0]["scope"] == tmp_path.name
    assert observed["memories"][0]["metadata"]["project"]["project_name"] == tmp_path.name

    thought = call_mcp(server, "engram_think", {"goal": "Which project scope is active?"})
    assert thought["scope"] == tmp_path.name
    assert f"scope={tmp_path.name}" in thought["context_packet"]
    assert f"root={tmp_path}" in thought["context_packet"]


def test_cli_work_record_does_not_shadow_top_level_command(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "engram.sqlite3"
    monkeypatch.setattr(sys, "argv", ["engram", "--db", str(db), "work", "start", "Fix CLI", "--scope", "cli"])
    cli_main()
    started = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "engram",
            "--db",
            str(db),
            "work",
            "record",
            started["session_id"],
            "test_failed",
            "CLI record failed because --command shadowed parser dest.",
            "--command",
            "uv run pytest -q",
        ],
    )
    cli_main()
    recorded = json.loads(capsys.readouterr().out)

    assert recorded["memories"]
    assert any(memory["type"] == "error" for memory in recorded["memories"])


def test_cli_think_table_format_preserves_default_json(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "engram.sqlite3"
    monkeypatch.setattr(
        sys,
        "argv",
        ["engram", "--db", str(db), "observe", "Decision: CLI tables should show Engram savings.", "--scope", "cli"],
    )
    cli_main()
    capsys.readouterr()

    monkeypatch.setattr(
        sys,
        "argv",
        ["engram", "--db", str(db), "think", "How should CLI tables work?", "--scope", "cli", "--baseline-tokens", "2000"],
    )
    cli_main()
    default_output = capsys.readouterr().out
    parsed = json.loads(default_output)

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "engram",
            "--db",
            str(db),
            "think",
            "How should CLI tables work?",
            "--scope",
            "cli",
            "--baseline-tokens",
            "2000",
            "--format",
            "table",
        ],
    )
    cli_main()
    table_output = capsys.readouterr().out

    assert "CLI tables should show Engram savings" in parsed["context_packet"]
    assert "Engram Context Savings" in table_output
    assert "Savings" in table_output
    assert "measured" in table_output
    assert "context_stats" not in table_output


def test_cli_work_prepare_table_format(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "engram.sqlite3"
    monkeypatch.setattr(
        sys,
        "argv",
        ["engram", "--db", str(db), "observe", "Decision: work prepare table output should stay readable.", "--scope", "cli"],
    )
    cli_main()
    capsys.readouterr()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "engram",
            "--db",
            str(db),
            "work",
            "prepare",
            "Check CLI prepare table output",
            "--scope",
            "cli",
            "--baseline-tokens",
            "2500",
            "--format",
            "table",
        ],
    )
    cli_main()
    output = capsys.readouterr().out

    assert "work prepare table output should stay readable" in output
    assert "Engram Context Savings" in output
    assert "Engram Prepare Summary" in output
    assert "measured" in output


def test_cli_observe_can_submit_assistant_inferred_memory_to_inbox(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "engram.sqlite3"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "engram",
            "--db",
            str(db),
            "observe",
            "Maybe FragileIdea exists.",
            "--scope",
            "cli",
            "--kind",
            "assistant",
            "--actor",
            "assistant",
        ],
    )
    cli_main()
    capsys.readouterr()

    monkeypatch.setattr(sys, "argv", ["engram", "--db", str(db), "inbox", "--scope", "cli"])
    cli_main()
    inbox = json.loads(capsys.readouterr().out)

    assert inbox


def test_cli_uses_engram_db_path_env_by_default(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "env.sqlite3"
    monkeypatch.setenv("ENGRAM_DB_PATH", str(db))
    monkeypatch.setattr(sys, "argv", ["engram", "observe", "Decision: CLI should honor ENGRAM_DB_PATH.", "--scope", "cli"])

    cli_main()
    observed = json.loads(capsys.readouterr().out)

    assert db.exists()
    assert observed["memories"]


def test_cli_bench_anti_repeat_writes_reports(monkeypatch, tmp_path, capsys) -> None:
    output = tmp_path / "bench-report"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "engram",
            "bench",
            "anti-repeat",
            "--dataset",
            "benchmarks/datasets/smoke/anti_repeat.jsonl",
            "--output",
            str(output),
        ],
    )

    cli_main()
    run = json.loads(capsys.readouterr().out)

    assert run["name"] == "anti-repeat"
    assert run["metrics"]["pass_rate"] == 1.0
    assert (output / "results.json").exists()
    assert "# Engram Benchmark: anti-repeat" in (output / "report.md").read_text(encoding="utf-8")


def test_bench_longmemeval_tiny_fixture_reports_recall() -> None:
    run = run_longmemeval_benchmark(
        runtime(),
        BenchmarkLongMemEvalRequest(data="benchmarks/datasets/smoke/longmemeval_tiny.jsonl"),
    )

    assert run.name == "longmemeval-retrieval"
    assert run.metrics["recall_at_5"] == 1.0
    assert run.metrics["mrr"] > 0
    assert all("selected_session_ids" in result.details for result in run.case_results)


def test_anti_repeat_benchmark_scores_lesson_and_proof_recall() -> None:
    run = run_anti_repeat_benchmark(
        runtime(),
        BenchmarkAntiRepeatRequest(dataset="benchmarks/datasets/smoke/anti_repeat.jsonl"),
    )

    assert run.metrics["engram_anti_repeat_score"] == 1.0
    assert run.metrics["lesson_recall_rate"] == 1.0
    assert run.metrics["proof_test_recall_rate"] == 1.0
    assert run.config["dataset_hash"]
    assert run.config["engram_version"]


def test_compare_benchmark_runs_local_baselines() -> None:
    run = run_compare_benchmark(
        runtime(),
        BenchmarkCompareRequest(dataset="benchmarks/datasets/smoke/anti_repeat.jsonl", system="all"),
    )

    assert run.system == "engram,full-history,no-memory"
    assert run.metrics["engram.pass_rate"] == 1.0
    assert run.metrics["full-history.engram_anti_repeat_score"] < run.metrics["engram.engram_anti_repeat_score"]
    assert run.metrics["no-memory.engram_anti_repeat_score"] < run.metrics["full-history.engram_anti_repeat_score"]
    assert run.metrics["engram_vs_no_memory_delta"] > 0


def test_compare_benchmark_runs_external_subprocess_adapter() -> None:
    command = f"{sys.executable} tests/fixtures/anti_repeat_external_adapter.py"
    run = run_compare_benchmark(
        runtime(),
        BenchmarkCompareRequest(
            dataset="benchmarks/datasets/smoke/anti_repeat.jsonl",
            system="engram,external",
            adapter_name="fixture",
            adapter_command=command,
        ),
    )

    assert run.system == "engram,external"
    assert run.metrics["engram.engram_anti_repeat_score"] == 1.0
    assert run.metrics["fixture.expected_phrase_recall_rate"] == 1.0
    assert all(result.details["system"] in {"engram", "fixture"} for result in run.case_results)


def test_compare_benchmark_external_adapter_validation() -> None:
    try:
        run_compare_benchmark(
            runtime(),
            BenchmarkCompareRequest(dataset="benchmarks/datasets/smoke/anti_repeat.jsonl", system="external"),
        )
    except ValueError as exc:
        assert "--adapter-command is required" in str(exc)
    else:
        raise AssertionError("external adapter without command should fail")


def test_cli_payload_preserves_adapter_command() -> None:
    args = types.SimpleNamespace(
        command="bench",
        bench_command="compare",
        _engram_handler="engram_bench_compare",
        dataset="benchmarks/datasets/smoke/anti_repeat.jsonl",
        system="external",
        adapter_command="python tests/fixtures/anti_repeat_external_adapter.py",
        version="0.10.1",
    )

    payload = cli_payload(args)

    assert payload["adapter_command"] == "python tests/fixtures/anti_repeat_external_adapter.py"
    assert "bench_command" not in payload


def test_compare_benchmark_mem0_adapter_with_fake_client(monkeypatch) -> None:
    class FakeMemory:
        def __init__(self) -> None:
            self.rows: dict[str, list[str]] = {}

        def add(self, text=None, *, messages=None, user_id="default", metadata=None):
            if messages:
                text = "\n".join(str(message.get("content", "")) for message in messages)
            self.rows.setdefault(user_id, []).append(str(text))

        def search(self, query, *, user_id="default", limit=12):
            return [{"memory": item} for item in self.rows.get(user_id, [])[:limit]]

    fake_module = types.SimpleNamespace(Memory=FakeMemory, MemoryClient=lambda api_key=None: FakeMemory())
    monkeypatch.setitem(sys.modules, "mem0", fake_module)

    run = run_compare_benchmark(
        runtime(),
        BenchmarkCompareRequest(dataset="benchmarks/datasets/smoke/anti_repeat.jsonl", system="mem0"),
    )

    assert run.system == "mem0"
    assert run.metrics["mem0.engram_anti_repeat_score"] > 0
    assert all(result.details["system"] == "mem0" for result in run.case_results)


def test_benchmark_dataset_validation_reports_missing_fields(tmp_path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"scenario_id":"bad","session_2_prompt":"Fix it"}\n', encoding="utf-8")

    try:
        run_anti_repeat_benchmark(runtime(), BenchmarkAntiRepeatRequest(dataset=str(bad)))
    except ValueError as exc:
        assert "missing required field session_1_events" in str(exc)
    else:
        raise AssertionError("invalid benchmark dataset should fail")


def test_cli_replay_run_missing_file_exits_nonzero(monkeypatch, tmp_path, capsys) -> None:
    missing = tmp_path / "missing.json"
    monkeypatch.setattr(sys, "argv", ["engram", "--db", str(tmp_path / "engram.sqlite3"), "replay", "run", str(missing)])

    try:
        cli_main()
    except SystemExit as exc:
        assert exc.code == 1
    assert "replay file error" in capsys.readouterr().err


def test_cli_error_book_returns_flat_and_structured_entries(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "engram.sqlite3"
    monkeypatch.setattr(
        sys,
        "argv",
        ["engram", "--db", str(db), "work", "start", "Fix recall", "--scope", "cli", "--agent", "codex"],
    )
    cli_main()
    started = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "engram",
            "--db",
            str(db),
            "work",
            "record",
            started["session_id"],
            "test_failed",
            "Recall failed because lifecycle state was ignored.",
            "--file",
            "server/engram/service.py",
            "--test",
            "tests/test_runtime.py",
        ],
    )
    cli_main()
    capsys.readouterr()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "engram",
            "--db",
            str(db),
            "work",
            "finish",
            started["session_id"],
            "Fixed recall by filtering active and reinforced lifecycle states.",
            "--file",
            "server/engram/service.py",
            "--test",
            "tests/test_runtime.py",
        ],
    )
    cli_main()
    capsys.readouterr()

    monkeypatch.setattr(sys, "argv", ["engram", "--db", str(db), "error-book", "--scope", "cli"])
    cli_main()
    flat = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        sys,
        "argv",
        ["engram", "--db", str(db), "error-book", "--scope", "cli", "--mode", "structured"],
    )
    cli_main()
    structured = json.loads(capsys.readouterr().out)

    assert any("Recall failed" in item["content"] for item in flat)
    assert any(item["fix"] and "Fixed recall" in item["fix"] for item in structured)
    assert any(item["proof_test"] == "tests/test_runtime.py" for item in structured)


def test_observe_extracts_typed_memories() -> None:
    mem = runtime()
    result = mem.observe(ObservedEvent(scope="demo", content="Remember: I prefer concise engineering plans for Engram decisions."))

    types = {memory.type.value for memory in result.memories}
    assert "episode" in types
    assert "preference" in types
    assert "entity" in types


def test_think_recalls_preference_without_full_history() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="Remember: I prefer concise engineering plans for Engram decisions."))

    workspace = mem.think(ThinkRequest(scope="demo", goal="How should I write the next engineering plan?", budget_tokens=400))

    assert "prefer concise engineering plans" in workspace.context_packet
    assert workspace.trace_id
    assert len(workspace.memories) >= 1


def test_think_reports_provider_independent_context_stats() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="Decision: Engram should meter context without relying on provider token APIs."))

    workspace = mem.think(
        ThinkRequest(
            scope="demo",
            goal="How should Engram meter context?",
            budget_tokens=500,
            provider_profile=ProviderProfile.CLAUDE,
            baseline_tokens=2_000,
        )
    )

    assert workspace.context_stats is not None
    assert workspace.context_stats.provider_profile == ProviderProfile.CLAUDE
    assert workspace.context_stats.packet_tokens_estimated > 0
    assert workspace.context_stats.packet_bytes >= workspace.context_stats.packet_chars
    assert workspace.context_stats.baseline_tokens_estimated == 2_000
    assert workspace.context_stats.savings_confidence == SavingsConfidence.MEASURED
    assert workspace.context_stats.estimated_context_savings_percent is not None
    assert "context_stats" not in workspace.context_packet


def test_context_stats_table_reports_measured_estimated_and_hidden_values() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="Decision: show Engram context savings in a table."))

    measured = mem.think(
        ThinkRequest(
            scope="demo",
            goal="How should Engram show context savings?",
            baseline_tokens=2_000,
            provider_profile=ProviderProfile.CODEX,
        )
    )
    estimated = mem.think(
        ThinkRequest(
            scope="demo",
            goal="How should Engram show context savings?",
            baseline_text="Prior session context. " * 200,
            provider_profile=ProviderProfile.CLAUDE,
        )
    )

    measured_table = render_context_stats_table(measured.context_stats)
    estimated_table = render_context_stats_table(estimated.context_stats)
    hidden_table = render_context_stats_table(None)

    assert "Engram Context Savings" in measured_table
    assert "Packet tokens" in measured_table
    assert "Savings" in measured_table
    assert "measured" in measured_table
    assert "estimated" in estimated_table
    assert "context stats hidden" in hidden_table


def test_think_marks_savings_unavailable_without_observed_baseline() -> None:
    mem = runtime()

    workspace = mem.think(ThinkRequest(scope="demo", goal="Unrelated cold start", show_context_stats=True))

    assert workspace.context_stats is not None
    assert workspace.context_stats.baseline_tokens_estimated is None
    assert workspace.context_stats.estimated_context_savings_percent is None
    assert workspace.context_stats.savings_confidence == SavingsConfidence.UNAVAILABLE
    assert workspace.context_stats.abstained


def test_context_stats_can_be_hidden_from_response() -> None:
    mem = runtime()

    workspace = mem.think(ThinkRequest(scope="demo", goal="Hide context stats", show_context_stats=False))

    assert workspace.context_stats is None


def test_decay_ranking_prefers_fresh_memory_unless_pinned() -> None:
    mem = runtime()
    old = mem._insert_memory(
        MemoryCandidate(type=MemoryType.FACT, content="Graph recall bug prefers alias fix.", confidence=0.9, importance=0.7),
        "demo",
        None,
        forced_evidence=EvidenceClass.TEST_PROVEN,
    )
    fresh = mem._insert_memory(
        MemoryCandidate(type=MemoryType.FACT, content="Graph recall bug prefers alias fix with fresh context.", confidence=0.9, importance=0.7),
        "demo",
        None,
        forced_evidence=EvidenceClass.TEST_PROVEN,
    )
    old_time = (datetime.now(UTC) - timedelta(days=365)).isoformat()
    mem.db.execute("UPDATE memories SET updated_at = ?, created_at = ? WHERE id = ?", (old_time, old_time, old.id))

    workspace = mem.think(ThinkRequest(scope="demo", goal="How should we fix graph recall bug alias?", budget_tokens=700))
    selected = [item.memory.id for item in workspace.memories]

    assert selected.index(fresh.id) < selected.index(old.id)
    assert any("decay:" in reason for item in workspace.memories if item.memory.id == old.id for reason in item.reasons)

    mem.update_memory(old.id, MemoryUpdateRequest(action=MemoryMutationAction.PIN, actor="test", reason="mission critical"))
    pinned = mem.think(ThinkRequest(scope="demo", goal="How should we fix graph recall bug alias?", budget_tokens=700))

    assert old.id in [item.memory.id for item in pinned.memories]
    assert not any("decay:" in reason for item in pinned.memories if item.memory.id == old.id for reason in item.reasons)


def test_think_surfaces_decision_and_open_loop() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="Decision: Engram v1 uses deterministic activation before learned policies."))
    mem.observe(ObservedEvent(scope="demo", content="Next we should benchmark graph activation against vector-only recall."))

    workspace = mem.think(ThinkRequest(scope="demo", goal="What should we build next for Engram?", budget_tokens=600))

    assert "deterministic activation" in workspace.context_packet
    assert "benchmark graph activation" in workspace.context_packet


def test_graph_expansion_recalls_related_entity_context() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="RepoRecall is related to repository memory and code retrieval."))
    mem.observe(ObservedEvent(scope="demo", content="Engram should not be confused with RepoRecall, but can learn from its recall patterns."))

    workspace = mem.think(ThinkRequest(scope="demo", goal="What context exists around RepoRecall?", budget_tokens=700))

    assert "RepoRecall" in workspace.context_packet
    assert any("graph:" in reason for item in workspace.memories for reason in item.reasons)


def test_observe_defers_graph_link_inference_until_after_commit() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="RepoRecall is related to repository memory and code retrieval."))
    mem.drain_link_tasks()
    mem.context.link_worker = SlowLinkWorker()

    started = time.perf_counter()
    mem.observe(ObservedEvent(scope="demo", content="Engram can learn from RepoRecall graph activation patterns."))
    elapsed = time.perf_counter() - started
    mem.drain_link_tasks()

    assert elapsed < 0.15


def test_link_task_timeout_does_not_break_recall() -> None:
    mem = runtime()
    future = mem.context.link_executor.submit(time.sleep, 0.05)
    with mem.context.link_futures_lock:
        mem.context.link_futures.append(future)

    mem.drain_link_tasks(timeout=0.001)

    with mem.context.link_futures_lock:
        assert mem.context.link_futures

    time.sleep(0.06)
    mem.drain_link_tasks(timeout=0.001)

    with mem.context.link_futures_lock:
        assert mem.context.link_futures == []


def test_sleep_archives_duplicates() -> None:
    mem = runtime()
    for _ in range(3):
        mem.observe(ObservedEvent(scope="demo", content="Decision: Use SQLite for local-first storage."))

    result = mem.sleep(SleepRequest(scope="demo"))
    decisions = mem.list_memories("demo", memory_type="decision", status="all")

    assert len(decisions) == 1
    assert decisions[0].status == LifecycleState.REINFORCED.value
    assert decisions[0].reinforced_count >= 2
    assert result.reinforced_memories >= 0


def test_low_quality_inferred_memory_is_raw_and_not_recalled() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", kind="assistant", actor="assistant", content="Maybe GraphThing exists."))

    raw = mem.list_memories("demo", status="raw")
    workspace = mem.think(ThinkRequest(scope="demo", goal="What is GraphThing?", budget_tokens=400))

    assert any(memory.type == MemoryType.ENTITY for memory in raw)
    assert all(memory.memory.status != LifecycleState.RAW.value for memory in workspace.memories)


def test_duplicate_admission_writes_audit_entry() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="Decision: Use SQLite for local-first storage."))
    mem.observe(ObservedEvent(scope="demo", content="Decision: Use SQLite for local-first storage."))

    decisions = mem.list_memories("demo", memory_type="decision", status="all")
    audit = mem.audit(memory_id=decisions[0].id)

    assert len(decisions) == 1
    assert any(entry.action == "reinforce" for entry in audit)


def test_user_correction_contradicts_older_memory() -> None:
    mem = runtime()
    old = mem.observe(ObservedEvent(scope="demo", content="Decision: Engram should build a source code index.")).memories
    started = mem.start_work(WorkStartRequest(scope="demo", goal="Correct mission", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.USER_CORRECTION,
            content="Do not build a source code index inside Engram.",
        )
    )

    old_decision = next(memory for memory in old if memory.type == MemoryType.DECISION)
    updated = mem.get_memory(old_decision.id)
    workspace = mem.think(ThinkRequest(scope="demo", goal="Should Engram index code?", budget_tokens=700))

    assert updated is not None
    assert updated.status == LifecycleState.CONTRADICTED.value
    assert "Do not build a source code index" in workspace.context_packet
    assert "Decision: Engram should build a source code index" not in workspace.context_packet


def test_manual_memory_update_pins_and_audits() -> None:
    mem = runtime()
    memory = mem._insert_memory(
        MemoryCandidate(type=MemoryType.FACT, content="Engram audit controls are inspectable.", confidence=0.8, importance=0.7),
        "demo",
        None,
    )

    updated = mem.update_memory(
        memory.id,
        MemoryUpdateRequest(action=MemoryMutationAction.PIN, actor="test", reason="important invariant"),
    )
    audit = mem.audit(memory_id=memory.id)

    assert updated.pinned
    assert any(entry.reason == "important invariant" for entry in audit)


def test_structured_error_book_links_failure_fix_and_proof() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="repo/engram", goal="Fix failure", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Recall failed because lifecycle state was ignored.",
            files=["server/engram/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )
    mem.finish_work(
        WorkFinishRequest(
            session_id=started.session_id,
            outcome="Fixed recall by filtering active and reinforced lifecycle states.",
            files=["server/engram/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )

    structured = mem.error_book("repo/engram", mode="structured")

    assert structured
    assert any(entry["fix"] and "Fixed recall" in entry["fix"] for entry in structured)
    assert any(entry["proof_test"] == "tests/test_runtime.py" for entry in structured)


def test_lesson_card_is_created_and_prioritized_in_prepare() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="repo/engram", goal="Fix alias failure", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Graph recall failed because link.type shadowed memory.type.",
            files=["server/engram/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )
    mem.finish_work(
        WorkFinishRequest(
            session_id=started.session_id,
            outcome="Use explicit SQL aliases for link_type and memory type.",
            files=["server/engram/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )

    lessons = mem.list_lessons("repo/engram")
    context = mem.prepare_work(
        WorkPrepareRequest(scope="repo/engram", goal="Fix graph recall alias issue", files=["server/engram/service.py"])
    )

    assert lessons
    assert lessons[0].fix and "SQL aliases" in lessons[0].fix
    assert "# Lessons" in context.workspace.context_packet
    assert "Graph recall failed" in context.workspace.context_packet


def test_successful_outcome_boosts_recalled_lesson_utility() -> None:
    mem = runtime()
    seed = mem.start_work(WorkStartRequest(scope="repo/engram", goal="Fix graph recall", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=seed.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Graph recall failed because alias columns collided.",
            files=["server/engram/recall_service.py"],
            tests=["tests/test_runtime.py::test_graph"],
        )
    )
    mem.finish_work(
        WorkFinishRequest(
            session_id=seed.session_id,
            outcome="Fixed graph recall by using explicit aliases.",
            files=["server/engram/recall_service.py"],
            tests=["tests/test_runtime.py::test_graph"],
        )
    )
    lesson = mem.list_lessons("repo/engram")[0]

    followup = mem.start_work(WorkStartRequest(scope="repo/engram", goal="Fix graph recall again", agent="codex"))
    mem.prepare_work(
        WorkPrepareRequest(
            session_id=followup.session_id,
            scope="repo/engram",
            goal="Fix graph recall alias collision",
            files=["server/engram/recall_service.py"],
        )
    )
    mem.finish_work(
        WorkFinishRequest(
            session_id=followup.session_id,
            outcome="Used the prior alias lesson and tests passed.",
            files=["server/engram/recall_service.py"],
            tests=["tests/test_runtime.py::test_graph"],
        )
    )
    boosted = mem.get_lesson(lesson.id)

    assert boosted is not None
    assert boosted.utility_score > 0
    assert boosted.last_feedback_at is not None


def test_inbox_quarantines_and_approves_raw_memory() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", kind="assistant", actor="assistant", content="Maybe FragileIdea exists."))

    inbox = mem.list_inbox("demo")
    assert inbox
    raw_memory = mem.get_memory(inbox[0].memory_id)
    assert raw_memory is not None
    assert raw_memory.status == LifecycleState.RAW.value

    updated = mem.update_inbox(
        inbox[0].id,
        MemoryReviewUpdateRequest(action=MemoryReviewAction.APPROVE, actor="test", reason="verified"),
    )
    approved = mem.get_memory(updated.memory_id)

    assert updated.status == "approved"
    assert approved is not None
    assert approved.status == LifecycleState.ACTIVE.value


def test_eval_setup_and_replay_surfaces() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="repo/engram", goal="Fix repeated failure", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Hook failed because session file was missing.",
            files=["server/engram/hook_adapter.py"],
        )
    )

    run = mem.run_eval(EvalRunRequest(scope="repo/engram", name="unit"))
    setup = mem.setup_plan(SetupRequest(agent="claude"))
    replay = mem.export_replay("repo/engram")
    replayed = mem.run_replay(replay)

    assert any(metric.name == "lesson_count" for metric in run.metrics)
    assert "docs/integrations/claude-settings.engram.example.json" in setup.files
    assert "CLAUDE.md" in setup.target_files
    assert replay["events"]
    assert replayed["events_replayed"] >= 1


def test_onboarding_fragility_and_lesson_pack_surfaces(tmp_path) -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="repo/engram", goal="Fix fragile recall", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Recall service failed because FTS rows were stale.",
            files=["server/engram/recall_service.py"],
            commands=["uv run pytest -q"],
            tests=["tests/test_runtime.py::test_recall"],
        )
    )
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.APPROACH_REJECTED,
            content="Do not fix stale FTS by indexing source code.",
            files=["server/engram/recall_service.py"],
        )
    )
    mem.finish_work(
        WorkFinishRequest(
            session_id=started.session_id,
            outcome="Fixed stale FTS by rebuilding active memory rows.",
            files=["server/engram/recall_service.py"],
            tests=["tests/test_runtime.py::test_recall"],
        )
    )

    onboarding = mem.onboarding_packet(OnboardingRequest(scope="repo/engram", limit=5))
    fragility = mem.fragility_report(FragilityRequest(scope="repo/engram", file="server/engram/recall_service.py"))

    assert onboarding.lessons
    assert "uv run pytest -q" in onboarding.useful_commands
    assert fragility.items
    assert fragility.items[0].file == "server/engram/recall_service.py"
    assert fragility.items[0].lessons

    pack_path = tmp_path / "lessons.engram.json"
    pack = mem.export_lesson_pack(LessonPackExportRequest(scope="repo/engram", output=str(pack_path)))
    imported = mem.import_lesson_pack(LessonPackImportRequest(path=str(pack_path), scope="repo/other"))

    assert pack_path.exists()
    assert pack.lessons
    assert imported.imported == len(pack.lessons)
    assert imported.status == "raw"
    assert mem.list_lessons("repo/other", status="raw")
    assert not mem.list_lessons("repo/other", status="active")


def test_setup_plan_includes_policy_mode_and_hook_commands() -> None:
    mem = runtime()

    plan = mem.setup_plan(SetupRequest(agent="claude", policy_mode="enforce"))

    assert plan.policy_mode == "enforce"
    assert any("--policy enforce" in check for check in plan.checks)


def test_setup_apply_detects_existing_agent_instruction_files(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("# Existing Agent Rules\n\nKeep this line.\n", encoding="utf-8")
    mem = runtime()

    plan = mem.setup_plan(SetupRequest(agent="all", dry_run=False))

    assert plan.applied_files == ["AGENTS.md"]
    assert plan.target_files == ["AGENTS.md"]
    agents = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "Keep this line." in agents
    assert "<!-- engram:start -->" in agents
    assert "engram_record" in agents
    assert not (tmp_path / "CLAUDE.md").exists()
    assert not (tmp_path / "OPENCODE.md").exists()
    assert not (tmp_path / "CLINE.md").exists()


def test_setup_apply_explicit_agent_writes_that_agent_file(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    mem = runtime()

    plan = mem.setup_plan(SetupRequest(agent="claude", dry_run=False))

    assert plan.applied_files == ["CLAUDE.md"]
    claude = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert "Engram Memory (Claude Code)" in claude

    plan_again = mem.setup_plan(SetupRequest(agent="codex", dry_run=False))
    agents_again = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    assert plan_again.applied_files == ["AGENTS.md"]
    assert agents_again.count("<!-- engram:start -->") == 1


def test_setup_apply_can_target_explicit_directory(tmp_path) -> None:
    mem = runtime()
    target = tmp_path / "target"
    target.mkdir()

    plan = mem.setup_plan(SetupRequest(agent="codex", dry_run=False, target_dir=str(target)))

    assert plan.applied_files == ["AGENTS.md"]
    assert (target / "AGENTS.md").exists()
    assert not (tmp_path / "AGENTS.md").exists()


def test_memory_intent_limits_context_packet() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="Preference: use concise engineering prose."))
    mem.observe(ObservedEvent(scope="demo", content="Decision: keep Engram separate from RepoRecall."))
    mem.observe(ObservedEvent(scope="demo", content="Fact: RepoRecall indexes code, Engram stores experience."))
    mem.observe(ObservedEvent(scope="demo", content="Next we should test intent-aware recall."))

    full = mem.think(ThinkRequest(scope="demo", goal="How should Engram proceed?", intent=MemoryIntent.FULL, budget_tokens=900))
    working = mem.think(
        ThinkRequest(scope="demo", goal="How should Engram proceed?", intent=MemoryIntent.WORKING_ONLY, budget_tokens=900)
    )

    assert len(working.context_packet) < len(full.context_packet)
    assert "# Memory Intent\nworking_only" in working.context_packet


def test_work_memory_surfaces_prior_failure_warning() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="repo/engram", goal="Fix graph recall", agent="claude"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Graph recall failed because joined link.type shadowed memory.type.",
            files=["server/engram/service.py"],
            tests=["tests/test_runtime.py::test_graph_expansion_recalls_related_entity_context"],
        )
    )

    context = mem.prepare_work(
        WorkPrepareRequest(
            scope="repo/engram",
            goal="Modify graph recall query",
            files=["server/engram/service.py"],
            budget_tokens=900,
        )
    )

    assert "Prior failure" in context.workspace.context_packet
    assert "link.type shadowed memory.type" in context.workspace.context_packet
    assert context.warnings


def test_sleep_updates_wiki_and_error_book() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="repo/engram", goal="Improve tests", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.APPROACH_REJECTED,
            content="Do not build a source-code index inside Engram; reference file paths only.",
            files=["docs/architecture.md"],
        )
    )

    mem.sleep(SleepRequest(scope="repo/engram"))

    pages = mem.list_wiki_pages("repo/engram")
    error_book = mem.error_book("repo/engram")
    assert "error-book.md" in pages
    assert any("source-code index" in memory.content for memory in error_book)


def test_minimal_mcp_lists_tools(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    server = McpServer()
    response = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert response is not None
    tool_names = {tool["name"] for tool in response["result"]["tools"]}
    assert {
        "engram_observe",
        "engram_think",
        "engram_start",
        "engram_prepare",
        "engram_record",
        "engram_finish",
        "engram_lessons",
        "engram_inbox",
        "engram_integrity",
    }.issubset(tool_names)
    assert not any(name.startswith("mem_") for name in tool_names)


def test_mcp_tools_are_generated_from_registry(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    server = McpServer()
    response = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response is not None
    tools = response["result"]["tools"]
    registry_tools = {spec.name: spec for spec in COMMANDS if spec.mcp}

    assert {tool["name"] for tool in tools} == set(registry_tools)
    for tool in tools:
        spec = registry_tools[tool["name"]]
        assert tool["description"] == spec.description
        assert set(tool["inputSchema"].get("properties", {})) == set(spec.model.model_json_schema().get("properties", {}))


def test_mcp_observe_think_and_note_quarantine(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    server = McpServer()

    call_mcp(
        server,
        "engram_observe",
        {
            "scope": "mcp",
            "kind": "user",
            "actor": "user",
            "content": "Decision: MCP clients should call observe for raw conversational facts.",
        },
    )
    thought = call_mcp(
        server,
        "engram_think",
        {"scope": "mcp", "goal": "How should MCP clients store raw conversational facts?", "budget_tokens": 900},
    )
    assert "MCP clients should call observe" in thought["context_packet"]

    call_mcp(
        server,
        "engram_observe",
        {
            "scope": "mcp",
            "kind": "assistant",
            "actor": "assistant",
            "content": "Maybe FragileMcpIdea exists.",
        },
    )
    raw_inbox = call_mcp(server, "engram_inbox", {"scope": "mcp"})
    assert raw_inbox
    assert any(item["reason"] == "raw inferred memory requires review" for item in raw_inbox)

    started = call_mcp(server, "engram_start", {"scope": "mcp-note", "goal": "Probe note handling", "agent": "codex"})
    note = call_mcp(
        server,
        "engram_record",
        {
            "session_id": started["session_id"],
            "kind": "note",
            "content": "Maybe EveryAgent supports Claude-style pre-context hooks automatically.",
            "files": ["AGENTS.md"],
        },
    )
    assert note["memories"]
    assert all(memory["status"] == LifecycleState.RAW.value for memory in note["memories"])
    assert all(memory["evidence_class"] == "agent_inferred" for memory in note["memories"])
    note_inbox = call_mcp(server, "engram_inbox", {"scope": "mcp-note"})
    assert len(note_inbox) == len(note["memories"])
    assert all(item["reason"] == "agent note requires review" for item in note_inbox)


def test_hook_prompt_injects_context(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.runtime.observe(
        ObservedEvent(
            scope=tmp_path.name,
            content="Decision: avoid repeating graph recall SQL alias bugs.",
        )
    )

    exit_code = adapter.run(
        "UserPromptSubmit",
        "claude-code",
        {"session_id": "s1", "prompt": "Refactor graph recall SQL", "cwd": str(tmp_path)},
    )

    captured = capsys.readouterr()
    output = captured.out
    assert exit_code == 0
    assert "avoid repeating graph recall SQL alias bugs" in output
    # The slim hook packet must not echo boilerplate back at the agent.
    assert "# Goal" not in output
    assert "# Instruction" not in output
    assert "# Engram Warnings" not in output
    assert "Engram Context Savings" not in output
    assert "Engram Context Savings" in captured.err
    assert "Packet tokens" in captured.err
    assert "unavailable" in captured.err


def test_hook_policy_modes(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)

    off = HookAdapter(":memory:", "off")
    assert off.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Fix tests", "cwd": str(tmp_path)}) == 0
    assert capsys.readouterr().out == ""

    advisory = HookAdapter(":memory:", "advisory")
    assert advisory.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Fix tests", "cwd": str(tmp_path)}) == 0
    assert "Engram Advisory" in capsys.readouterr().out

    enforce = HookAdapter(":memory:", "enforce")
    exit_code = enforce.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "missing",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest -q"},
            "tool_response": {"output": "failed", "exit_code": 1},
        },
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "Policy Violation" in captured.err


def test_hook_post_tool_records_failure(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.run(
        "UserPromptSubmit",
        "claude-code",
        {"session_id": "s1", "prompt": "Fix tests", "cwd": str(tmp_path)},
    )
    capsys.readouterr()

    adapter.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest -q"},
            "tool_response": {"output": "tests/test_runtime.py failed with traceback", "exit_code": 1},
        },
    )

    error_book = adapter.runtime.error_book(tmp_path.name)
    assert any("pytest" in memory.content for memory in error_book)


def test_hook_second_prompt_silent_and_session_reused(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.runtime.observe(ObservedEvent(scope=tmp_path.name, content="Decision: keep recall SQL aliases explicit."))

    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    first = capsys.readouterr().out
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Refactor recall SQL aliases again", "cwd": str(tmp_path)})
    second = capsys.readouterr().out

    assert first != ""
    assert second == ""
    sessions = adapter.runtime.db.query("SELECT id FROM work_sessions")
    assert len(sessions) == 1
    hook_rows = adapter.runtime.db.query("SELECT * FROM hook_sessions")
    assert len(hook_rows) == 1
    assert hook_rows[0]["prompt_count"] == 2
    assert hook_rows[0]["injected_at"] is not None


def test_hook_session_start_injects_then_first_prompt_silent(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.runtime.observe(ObservedEvent(scope=tmp_path.name, content="Decision: keep recall SQL aliases explicit."))

    adapter.run("SessionStart", "claude-code", {"session_id": "s1", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    start_output = capsys.readouterr().out
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    prompt_output = capsys.readouterr().out

    assert "recall SQL aliases" in start_output
    # Same-topic first prompt after SessionStart: everything relevant is
    # already ledgered, so the delta pass abstains to silence.
    assert prompt_output == ""


def test_hook_session_start_after_compact_reinjects(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.runtime.observe(ObservedEvent(scope=tmp_path.name, content="Decision: keep recall SQL aliases explicit."))

    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    capsys.readouterr()
    adapter.run("SessionStart", "claude-code", {"session_id": "s1", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path), "source": "compact"})
    reinjected = capsys.readouterr().out

    # Compaction wiped the agent context: the ledger resets and the full
    # packet is spoken again.
    assert "recall SQL aliases" in reinjected


def test_hook_delta_injects_only_new_high_signal_then_ledgers(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    scope = tmp_path.name

    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Tune recall ranking weights", "cwd": str(tmp_path)})
    capsys.readouterr()

    # New high-signal experience lands mid-session (another agent / lane).
    adapter.runtime._upsert_lesson(
        scope=scope,
        failure="payment webhook retry timeout handler crashed",
        trigger="payment webhook retry timeout",
        warning="Prior failure: payment webhook retry timeout handler crashed",
        fix="Use exponential backoff with a retry cap.",
        files=[],
        commands=[],
        proof_tests=["tests/test_pay.py"],
        source_memory_ids=[],
    )

    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Fix payment webhook retry timeout handler", "cwd": str(tmp_path)})
    delta = capsys.readouterr().out
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Fix payment webhook retry timeout handler", "cwd": str(tmp_path)})
    repeat = capsys.readouterr().out

    assert "payment webhook retry timeout" in delta
    assert repeat == ""


def test_hook_reinject_off_and_full_modes(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)

    off = HookAdapter(":memory:", reinject="off")
    off.runtime.observe(ObservedEvent(scope=tmp_path.name, content="Decision: keep recall SQL aliases explicit."))
    off.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    capsys.readouterr()
    off.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Now fix something unrelated entirely", "cwd": str(tmp_path)})
    assert capsys.readouterr().out == ""

    legacy = HookAdapter(":memory:", reinject="full")
    legacy.runtime.observe(ObservedEvent(scope=tmp_path.name, content="Decision: keep recall SQL aliases explicit."))
    legacy.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    capsys.readouterr()
    legacy.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    assert "recall SQL aliases" in capsys.readouterr().out


def test_hook_reactive_card_on_known_failure(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    scope = tmp_path.name
    adapter.runtime._upsert_lesson(
        scope=scope,
        failure="pytest payment webhook retry timeout failed",
        trigger="payment webhook retry timeout",
        warning="Prior failure: pytest payment webhook retry timeout failed",
        fix="Use exponential backoff with a retry cap.",
        files=[],
        commands=[],
        proof_tests=["tests/test_pay.py"],
        source_memory_ids=[],
    )

    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s2", "prompt": "Unrelated bootstrap prompt", "cwd": str(tmp_path)})
    capsys.readouterr()
    failure_payload = {
        "session_id": "s2",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {"command": "uv run pytest tests/test_pay.py -q"},
        "tool_response": {"output": "payment webhook retry timeout failed\n1 failed in 0.4s", "exit_code": 1},
    }
    adapter.run("PostToolUse", "claude-code", failure_payload)
    card_output = capsys.readouterr().out.strip()
    adapter.run("PostToolUse", "claude-code", failure_payload)
    repeat_output = capsys.readouterr().out.strip()

    payload = json.loads(card_output)
    context = payload["hookSpecificOutput"]["additionalContext"]
    assert payload["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "known failure" in context
    assert "exponential backoff" in context
    # The same lesson never speaks twice as a card in one session.
    assert repeat_output == ""


def test_hook_reactive_card_skips_first_occurrence(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")

    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Bootstrap", "cwd": str(tmp_path)})
    capsys.readouterr()
    adapter.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest tests/test_new.py -q"},
            "tool_response": {"output": "brand new failure nobody has seen\n1 failed", "exit_code": 1},
        },
    )

    # First-ever occurrence: there is no prior lesson, so Engram stays silent.
    assert capsys.readouterr().out == ""


def test_hook_post_tool_failure_event_routes_and_captures(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")

    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Bootstrap", "cwd": str(tmp_path)})
    capsys.readouterr()
    exit_code = adapter.run(
        "PostToolUseFailure",
        "claude-code",
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest tests/test_pay.py -q"},
            "error": "Command timed out after 120s",
        },
    )

    assert exit_code == 0
    events = adapter.runtime.db.query("SELECT kind, content FROM work_events WHERE kind IN ('test_failed', 'command_run')")
    assert events
    assert any("timed out" in str(row["content"]) for row in events)


def test_hook_stop_derives_tri_state(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.runtime.observe(ObservedEvent(scope=tmp_path.name, content="Decision: keep recall SQL aliases explicit."))

    def tool_payload(session: str, output: str, exit_code: int) -> dict:
        return {
            "session_id": session,
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest -q"},
            "tool_response": {"output": output, "exit_code": exit_code},
        }

    # Failure with no later pass -> failed.
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "fail", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    adapter.run("PostToolUse", "claude-code", tool_payload("fail", "tests/test_x.py 1 failed", 1))
    adapter.run("Stop", "claude-code", {"session_id": "fail", "cwd": str(tmp_path)})

    # Failure then pass -> completed.
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "pass", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    adapter.run("PostToolUse", "claude-code", tool_payload("pass", "tests/test_x.py 1 failed", 1))
    adapter.run("PostToolUse", "claude-code", tool_payload("pass", "3 passed in 0.2s", 0))
    adapter.run("Stop", "claude-code", {"session_id": "pass", "cwd": str(tmp_path)})

    # No test evidence -> stopped, and no outcome reinforcement.
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "idle", "prompt": "Refactor recall SQL aliases", "cwd": str(tmp_path)})
    adapter.run("Stop", "claude-code", {"session_id": "idle", "cwd": str(tmp_path)})
    capsys.readouterr()

    statuses = {
        row["id"]: row["status"]
        for row in adapter.runtime.db.query("SELECT id, status FROM work_sessions")
    }
    by_key = {
        str(row["session_key"]): str(row["session_id"])
        for row in adapter.runtime.db.query("SELECT session_key, session_id FROM hook_sessions")
    }
    assert statuses[by_key["fail"]] == "failed"
    assert statuses[by_key["pass"]] == "completed"
    assert statuses[by_key["idle"]] == "stopped"
    idle_feedback = adapter.runtime.db.query(
        "SELECT * FROM memory_feedback WHERE session_id = ?",
        (by_key["idle"],),
    )
    assert idle_feedback == []


def test_hook_implicit_tool_session_is_remembered(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")

    adapter.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "orphan",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest -q"},
            "tool_response": {"output": "1 failed", "exit_code": 1},
        },
    )
    capsys.readouterr()

    rows = adapter.runtime.db.query("SELECT session_id FROM hook_sessions WHERE session_key = 'orphan'")
    assert rows
    # A follow-up tool event reuses the implicit session instead of leaking another.
    adapter.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "orphan",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest -q"},
            "tool_response": {"output": "2 failed", "exit_code": 1},
        },
    )
    assert len(adapter.runtime.db.query("SELECT id FROM work_sessions")) == 1


def test_hook_advisory_prints_once_per_session(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    advisory = HookAdapter(":memory:", "advisory")

    advisory.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Fix tests", "cwd": str(tmp_path)})
    first = capsys.readouterr().out
    advisory.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Fix tests again", "cwd": str(tmp_path)})
    second = capsys.readouterr().out

    assert "Engram Advisory" in first
    assert second == ""


def test_hook_output_clamped_below_10k(capsys) -> None:
    adapter = HookAdapter(":memory:")
    adapter._emit("x" * 20_000)
    output = capsys.readouterr().out
    assert len(output) < 10_000
    assert "truncated" in output


def test_think_slim_abstains_to_empty_packet() -> None:
    mem = runtime()
    workspace = mem.think(ThinkRequest(goal="completely unknown topic", scope="empty-scope", packet_style="slim"))
    assert workspace.context_packet == ""
    assert workspace.context_stats is not None
    assert workspace.context_stats.abstained is True


def test_think_abstained_false_when_lessons_present() -> None:
    mem = runtime()
    mem._upsert_lesson(
        scope="lesson-only",
        failure="payment webhook retry timeout handler crashed",
        trigger="payment webhook retry timeout",
        warning="Prior failure: payment webhook retry timeout handler crashed",
        fix="Use exponential backoff with a retry cap.",
        files=[],
        commands=[],
        proof_tests=[],
        source_memory_ids=[],
    )
    workspace = mem.think(ThinkRequest(goal="payment webhook retry timeout handler", scope="lesson-only", packet_style="slim"))
    assert "payment webhook retry timeout" in workspace.context_packet
    assert workspace.context_stats is not None
    assert workspace.context_stats.abstained is False
    assert workspace.lesson_ids


def test_feedback_updates_memory_utility_and_audit() -> None:
    mem = runtime()
    observed = mem.observe(ObservedEvent(scope="demo", content="Decision: use explicit link_type aliases in graph recall."))
    memory = next(item for item in observed.memories if item.type == MemoryType.DECISION)

    feedback = mem.feedback_memory(
        MemoryFeedbackRequest(
            scope="demo",
            memory_id=memory.id,
            signal=MemoryFeedbackSignal.HELPFUL,
            actor="test",
            reason="prevented a repeated SQL alias regression",
        )
    )
    updated = mem.get_memory(memory.id)
    audit = mem.audit(memory_id=memory.id)

    assert feedback.delta > 0
    assert updated is not None
    assert updated.utility_score > 0
    assert any(item.action == "feedback:helpful" for item in audit)


def test_prepare_finish_rewards_recalled_memories() -> None:
    mem = runtime()
    observed = mem.observe(ObservedEvent(scope="demo", content="Decision: call engram_prepare before substantial coding work."))
    memory = next(item for item in observed.memories if item.type == MemoryType.DECISION)
    started = mem.start_work(WorkStartRequest(scope="demo", goal="Use memory", agent="codex"))

    context = mem.prepare_work(
        WorkPrepareRequest(
            session_id=started.session_id,
            scope="demo",
            goal="How should substantial coding work begin?",
            budget_tokens=900,
        )
    )
    mem.finish_work(
        WorkFinishRequest(
            session_id=started.session_id,
            outcome="Used recalled memory and tests passed.",
            tests=["tests/test_runtime.py"],
        )
    )
    updated = mem.get_memory(memory.id)

    assert any(item.memory.id == memory.id for item in context.workspace.memories)
    assert updated is not None
    assert updated.utility_score > 0


def test_fts_sync_removes_archived_memory_from_index() -> None:
    mem = runtime()
    observed = mem.observe(ObservedEvent(scope="demo", content="Decision: raretoken_fts_archive should disappear after archive."))
    memory = next(item for item in observed.memories if item.type == MemoryType.DECISION)

    assert mem.db.query("SELECT * FROM memories_fts WHERE memory_id = ?", (memory.id,))
    mem.update_memory(memory.id, MemoryUpdateRequest(action=MemoryMutationAction.ARCHIVE, actor="test"))

    assert not mem.db.query("SELECT * FROM memories_fts WHERE memory_id = ?", (memory.id,))
    workspace = mem.think(ThinkRequest(scope="demo", goal="raretoken_fts_archive", budget_tokens=400))
    assert all(item.memory.id != memory.id for item in workspace.memories)


def test_supersession_does_not_contradict_unrelated_negation() -> None:
    mem = runtime()
    old = mem.observe(ObservedEvent(scope="demo", content="Decision: Engram should use SQLite for local storage.")).memories
    old_decision = next(memory for memory in old if memory.type == MemoryType.DECISION)

    mem.observe(ObservedEvent(scope="demo", content="Decision: Do not use SQLite table names in marketing copy."))
    updated = mem.get_memory(old_decision.id)

    assert updated is not None
    assert updated.status in {LifecycleState.ACTIVE.value, LifecycleState.REINFORCED.value}


def test_hook_classifier_uses_exit_code_before_error_words(tmp_path) -> None:
    adapter = HookAdapter(":memory:")

    kind = adapter._kind_for_tool(
        "PostToolUse",
        "Bash",
        {"command": "python script.py"},
        {"output": "handled expected error path successfully", "exit_code": 0},
    )
    failed = adapter._kind_for_tool(
        "PostToolUse",
        "Bash",
        {"command": "uv run pytest -q"},
        {"output": "1 failed, 2 passed", "exit_code": 1},
    )

    assert kind == WorkEventKind.COMMAND_RUN
    assert failed == WorkEventKind.TEST_FAILED


def test_hook_classifier_recognizes_pytest_summary_regexes() -> None:
    adapter = HookAdapter(":memory:")

    passed = adapter._kind_for_tool(
        "PostToolUse",
        "Bash",
        {"command": "uv run pytest -q"},
        {"output": "43 passed in 0.42s", "exit_code": 0},
    )
    failed = adapter._kind_for_tool(
        "PostToolUse",
        "Bash",
        {"command": "uv run pytest -q"},
        {"output": "1 failed, 42 passed in 0.42s"},
    )

    assert passed == WorkEventKind.TEST_PASSED
    assert failed == WorkEventKind.TEST_FAILED


def test_agent_inferred_decision_requires_inbox_review() -> None:
    mem = runtime()

    observed = mem.observe(
        ObservedEvent(
            scope="demo",
            kind=EventKind.ASSISTANT,
            actor="assistant",
            content="Decision: Maybe the cache should use Redis.",
        )
    )
    decision = next(memory for memory in observed.memories if memory.type == MemoryType.DECISION)

    assert decision.status == LifecycleState.RAW.value
    assert decision.evidence_class == EvidenceClass.AGENT_INFERRED
    assert any(item.memory_id == decision.id for item in mem.list_inbox("demo"))


def test_casual_decided_phrase_is_not_classified_as_decision() -> None:
    mem = runtime()

    observed = mem.observe(
        ObservedEvent(
            scope="demo",
            kind=EventKind.ASSISTANT,
            actor="assistant",
            content="I decided to take a break before continuing.",
        )
    )

    assert not any(memory.type == MemoryType.DECISION for memory in observed.memories)


def test_spoofed_evidence_class_does_not_bypass_inbox() -> None:
    mem = runtime()

    memory = mem._insert_memory(
        MemoryCandidate(
            type=MemoryType.DECISION,
            content="Decision: spoofed metadata should not become trusted evidence.",
            confidence=0.9,
            importance=0.9,
            metadata={"evidence_class": "test_proven"},
        ),
        "demo",
        None,
    )

    assert memory.evidence_class == EvidenceClass.AGENT_INFERRED
    assert memory.status == LifecycleState.RAW.value
    assert any(item.memory_id == memory.id for item in mem.list_inbox("demo"))


def test_type_flagged_agent_inferred_memory_stays_raw() -> None:
    mem = runtime()

    for memory_type in [
        MemoryType.USER_CORRECTION,
        MemoryType.WARNING,
        MemoryType.ERROR,
        MemoryType.REJECTED_APPROACH,
        MemoryType.DECISION,
    ]:
        memory = mem._insert_memory(
            MemoryCandidate(
                type=memory_type,
                content=f"{memory_type.value} inferred content should require review.",
                confidence=0.95,
                importance=0.95,
            ),
            "demo",
            None,
        )
        assert memory.status == LifecycleState.RAW.value


def test_duplicate_memory_keeps_strongest_evidence_class() -> None:
    mem = runtime()
    candidate = MemoryCandidate(type=MemoryType.TEST, content="tests/test_runtime.py proves recall integrity.", confidence=0.9, importance=0.8)

    first = mem._insert_memory(candidate, "demo", None, forced_evidence=EvidenceClass.TEST_PROVEN)
    second = mem._insert_memory(candidate, "demo", None, forced_evidence=EvidenceClass.AGENT_INFERRED)

    assert first.id == second.id
    assert second.evidence_class == EvidenceClass.TEST_PROVEN


def test_duplicate_raw_to_active_reinforcement_syncs_fts() -> None:
    mem = runtime()
    candidate = MemoryCandidate(
        type=MemoryType.FACT,
        content="FTS reinforcement token uniquereinforce should become searchable.",
        confidence=0.9,
        importance=0.8,
    )

    raw = mem._insert_memory(candidate, "demo", None)
    active = mem._insert_memory(candidate, "demo", None, forced_evidence=EvidenceClass.USER_STATED)
    fts_rows = mem.db.query("SELECT memory_id FROM memories_fts WHERE memory_id = ?", (raw.id,))

    assert raw.id == active.id
    assert active.status == LifecycleState.ACTIVE.value
    assert fts_rows


def test_supersession_caps_mass_contradiction_and_records_diagnostic() -> None:
    mem = runtime()
    shared = "alpha beta gamma delta epsilon zeta eta theta"
    for index in range(8):
        mem._insert_memory(
            MemoryCandidate(
                type=MemoryType.FACT,
                content=f"{shared} legacy behavior uniquevariant{index}",
                confidence=0.9,
                importance=0.8,
            ),
            "demo",
            None,
            forced_evidence=EvidenceClass.USER_STATED,
        )

    correction = mem._insert_memory(
        MemoryCandidate(
            type=MemoryType.USER_CORRECTION,
            content=f"User correction: {shared} legacy behavior is wrong and should be replaced.",
            confidence=0.95,
            importance=0.95,
        ),
        "demo",
        None,
        forced_evidence=EvidenceClass.USER_STATED,
    )
    contradicted = mem.list_memories("demo", status=LifecycleState.CONTRADICTED.value)
    diagnostics = mem.db.query("SELECT * FROM events WHERE scope = 'demo' AND content LIKE 'Diagnostic supersession_cap_hit:%'")

    assert correction.status == LifecycleState.ACTIVE.value
    assert len(contradicted) == 3
    assert diagnostics


def test_supersession_records_event_summary_under_cap() -> None:
    mem = runtime()
    shared = "alpha beta gamma delta epsilon zeta eta theta"
    first = mem._insert_memory(
        MemoryCandidate(
            type=MemoryType.FACT,
            content=f"{shared} legacy parser behavior remains enabled.",
            confidence=0.9,
            importance=0.8,
        ),
        "demo",
        None,
        forced_evidence=EvidenceClass.USER_STATED,
    )
    second = mem._insert_memory(
        MemoryCandidate(
            type=MemoryType.DECISION,
            content=f"Decision: {shared} legacy parser behavior remains enabled.",
            confidence=0.9,
            importance=0.8,
        ),
        "demo",
        None,
        forced_evidence=EvidenceClass.USER_STATED,
    )

    correction = mem._insert_memory(
        MemoryCandidate(
            type=MemoryType.USER_CORRECTION,
            content=f"User correction: {shared} legacy parser behavior is wrong and replaced.",
            confidence=0.95,
            importance=0.95,
        ),
        "demo",
        None,
        forced_evidence=EvidenceClass.USER_STATED,
    )
    rows = mem.db.query(
        "SELECT * FROM memory_mutations WHERE memory_id = ? AND action = 'supersession_event'",
        (correction.id,),
    )

    assert len(rows) == 1
    summary = json.loads(rows[0]["after_json"])
    assert set(summary["affected_memory_ids"]) == {first.id, second.id}
    assert all(item["state"] == LifecycleState.CONTRADICTED.value for item in summary["affected"])


def test_link_worker_requires_real_overlap_for_updates() -> None:
    mem = runtime()

    assert mem.link_worker.infer_link_type("Now use Redis.", "Decision: use SQLite storage.") is None
    assert (
        mem.link_worker.infer_link_type(
            "Updated recall graph storage now uses SQLite WAL transactions.",
            "Decision: recall graph storage uses SQLite rollback transactions.",
        )
        == "updates"
    )


def test_database_transaction_lock_handles_concurrent_writes(tmp_path) -> None:
    mem = MemoryRuntime(tmp_path / "engram.sqlite3")
    errors: list[BaseException] = []

    def write_memory(index: int) -> None:
        try:
            mem.observe(ObservedEvent(scope="demo", content=f"Decision: concurrent token_{index} write uses a serialized transaction."))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write_memory, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert len([memory for memory in mem.list_memories("demo") if "concurrent token_" in memory.content]) >= 8


def test_runtime_lock_blocks_second_process_semantics(tmp_path) -> None:
    first = MemoryRuntime(tmp_path / "engram.sqlite3")
    second = MemoryRuntime(tmp_path / "engram.sqlite3")

    with first.db.runtime_lock("sleep:demo"):
        try:
            with second.db.runtime_lock("sleep:demo"):
                raise AssertionError("second lock should not be acquired")
        except RuntimeError as exc:
            assert "already held" in str(exc)


def test_recent_lesson_requires_strong_match_before_merging_sources() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="demo", goal="Fix parser", agent="codex"))
    failure = mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Parser failed because quoted CSV commas were split incorrectly.",
            files=["parser.py"],
        )
    )
    lesson = mem.list_lessons("demo")[0]
    original_sources = set(lesson.source_memory_ids)

    unrelated = mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TASK_COMPLETED,
            content="Fixed dashboard colors by changing CSS tokens.",
            files=["style.css"],
        )
    )
    refreshed = mem.get_lesson(lesson.id)

    assert refreshed is not None
    assert set(refreshed.source_memory_ids) == original_sources
    assert original_sources <= {memory.id for memory in failure.memories}
    assert not ({memory.id for memory in unrelated.memories} - original_sources) & set(refreshed.source_memory_ids)


def test_recent_lesson_same_file_still_requires_content_match() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="demo", goal="Fix parser", agent="codex"))
    failure = mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Parser failed because quoted CSV commas were split incorrectly.",
            files=["parser.py"],
        )
    )
    lesson = mem.list_lessons("demo")[0]
    original_sources = set(lesson.source_memory_ids)

    unrelated = mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TASK_COMPLETED,
            content="Fixed parser button color by changing CSS tokens.",
            files=["parser.py"],
        )
    )
    refreshed = mem.get_lesson(lesson.id)

    assert refreshed is not None
    assert set(refreshed.source_memory_ids) == original_sources
    assert original_sources <= {memory.id for memory in failure.memories}
    assert not ({memory.id for memory in unrelated.memories} - original_sources) & set(refreshed.source_memory_ids)


def test_eval_reports_precision_decoys_and_real_stale_suppression() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="demo", goal="Fix recall", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Recall failed because stale graph edges were reused.",
            files=["server/engram/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )
    mem.finish_work(
        WorkFinishRequest(
            session_id=started.session_id,
            outcome="Fixed recall by filtering stale graph edges.",
            files=["server/engram/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )
    stale = mem.observe(ObservedEvent(scope="demo", content="Decision: stale graph edges should always be reused.")).memories
    for memory in stale:
        if "stale graph edges should always be reused" in memory.content:
            mem.update_memory(memory.id, MemoryUpdateRequest(action=MemoryMutationAction.CONTRADICT, target_memory_id=memory.id))

    run = mem.run_eval(EvalRunRequest(scope="demo", name="unit"))
    metrics = {metric.name: metric.value for metric in run.metrics}

    assert "precision_at_k" in metrics
    assert "decoy_contamination_rate" in metrics
    assert metrics["stale_suppression_rate"] == 1.0
    assert metrics["stale_candidates_seen"] >= 1
    assert metrics["stale_candidates_suppressed"] == metrics["stale_candidates_seen"]
    assert metrics["stale_candidates_leaked"] == 0


def test_eval_decoy_filter_is_relevance_based_not_overlap_based() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="demo", goal="Fix recall", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Recall failed because stale graph edges were reused.",
            files=["server/engram/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )
    mem._insert_memory(
        MemoryCandidate(
            type=MemoryType.FACT,
            content="Recall dashboards use compact panels and are unrelated decoy context.",
            confidence=0.95,
            importance=0.95,
        ),
        "demo",
        None,
        forced_evidence=EvidenceClass.USER_STATED,
    )

    run = mem.run_eval(EvalRunRequest(scope="demo", name="unit"))
    metrics = {metric.name: metric.value for metric in run.metrics}

    assert metrics["decoy_contamination_rate"] > 0


def test_lesson_relevance_is_id_or_artifact_based_not_substring() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="demo", goal="Fix recall", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Recall failed because stale graph edges were reused.",
            files=["server/engram/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )
    lesson = mem.list_lessons("demo")[0]
    decoy = mem._insert_memory(
        MemoryCandidate(
            type=MemoryType.FACT,
            content="stale graph edges are words in an unrelated dashboard note.",
            confidence=0.9,
            importance=0.8,
        ),
        "demo",
        None,
        forced_evidence=EvidenceClass.USER_STATED,
    )
    file_tag = mem._insert_memory(
        MemoryCandidate(
            type=MemoryType.FILE,
            content="server/engram/service.py",
            confidence=0.9,
            importance=0.8,
        ),
        "demo",
        None,
        forced_evidence=EvidenceClass.TEST_PROVEN,
    )

    assert not mem._lesson_memory_relevant(lesson, decoy)
    assert mem._lesson_memory_relevant(lesson, file_tag)


def test_cli_missing_memory_and_trace_exit_nonzero(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "engram.sqlite3"

    monkeypatch.setattr(sys, "argv", ["engram", "--db", str(db), "memory", "mem_missing"])
    try:
        cli_main()
    except SystemExit as exc:
        assert exc.code == 1
    assert "memory not found" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["engram", "--db", str(db), "trace", "trc_missing"])
    try:
        cli_main()
    except SystemExit as exc:
        assert exc.code == 1
    assert "trace not found" in capsys.readouterr().err


def test_mcp_work_schemas_include_metadata_fields() -> None:
    server = McpServer()
    tools = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert tools is not None
    by_name = {tool["name"]: tool for tool in tools["result"]["tools"]}

    assert "metadata" in by_name["engram_start"]["inputSchema"]["properties"]
    assert "metadata" in by_name["engram_record"]["inputSchema"]["properties"]
    assert "metadata" in by_name["engram_finish"]["inputSchema"]["properties"]
    assert "provider_profile" in by_name["engram_think"]["inputSchema"]["properties"]
    assert "baseline_tokens" in by_name["engram_prepare"]["inputSchema"]["properties"]


def test_integrity_verify_detects_and_repairs_fts_drift() -> None:
    mem = runtime()
    observed = mem.observe(ObservedEvent(scope="demo", content="Decision: integrity checks detect FTS drift."))
    memory = next(item for item in observed.memories if item.type == MemoryType.DECISION)
    mem.db.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory.id,))

    failed = mem.verify_integrity("demo")
    rebuilt = mem.rebuild_fts("demo")
    repaired = mem.verify_integrity("demo")

    assert failed["status"] == "failed"
    assert failed["issues"]["fts_missing_rows"] >= 1
    assert rebuilt["indexed"] >= 1
    assert repaired["status"] == "ok"


def test_embedding_metadata_drift_and_rebuild_enable_semantic_recall() -> None:
    mem = runtime()
    memory = mem._insert_memory(
        MemoryCandidate(type=MemoryType.FACT, content="Car repair workflow requires a hydraulic lift.", confidence=0.85, importance=0.55),
        "demo",
        None,
        forced_evidence=EvidenceClass.USER_STATED,
    )

    assert memory.embedding_provider == "hash"
    mem.embedding = FakeSemanticEmbedder()

    drift = mem.verify_integrity("demo")
    before = mem.think(ThinkRequest(scope="demo", goal="automobile maintenance", budget_tokens=400))
    rebuilt = mem.rebuild_embeddings("demo")
    repaired = mem.verify_integrity("demo")
    after = mem.think(ThinkRequest(scope="demo", goal="automobile maintenance", budget_tokens=400))

    assert drift["issues"]["embedding_drift_rows"] >= 1
    assert all(item.memory.id != memory.id for item in before.memories)
    assert rebuilt["updated"] >= 1
    assert rebuilt["embedding"]["provider"] == "fake-semantic"
    assert repaired["status"] == "ok"
    assert any(item.memory.id == memory.id and "embedding" in " ".join(item.reasons) for item in after.memories)


def test_cli_embeddings_rebuild_and_doctor_report_embedder(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "engram.sqlite3"
    monkeypatch.setattr(sys, "argv", ["engram", "--db", str(db), "observe", "Decision: embedding rebuild command is available.", "--scope", "demo"])
    cli_main()
    capsys.readouterr()

    monkeypatch.setattr(sys, "argv", ["engram", "--db", str(db), "embeddings", "rebuild", "--scope", "demo"])
    cli_main()
    rebuilt = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(sys, "argv", ["engram", "--db", str(db), "doctor"])
    cli_main()
    doctor = json.loads(capsys.readouterr().out)

    assert rebuilt["scope"] == "demo"
    assert rebuilt["embedding"]["provider"] == "hash"
    assert doctor["embedding"]["provider"] == "hash"


def test_replay_round_trip_preserves_event_sequence() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", kind=EventKind.USER, actor="user", content="Decision: replay keeps event order."))
    mem.observe(ObservedEvent(scope="demo", kind=EventKind.TOOL, actor="pytest", content="Test passed: replay order."))
    exported = mem.export_replay("demo")

    replayed = runtime()
    replayed.run_replay(exported)
    round_trip = replayed.export_replay("demo")

    original_events = [(item["kind"], item["actor"], item["content"]) for item in exported["events"]]
    replayed_events = [(item["kind"], item["actor"], item["content"]) for item in round_trip["events"]]
    assert replayed_events == original_events


def test_hook_failure_surfaces_in_next_prepare_packet(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    db = tmp_path / "engram.sqlite3"
    adapter = HookAdapter(db)
    payload = {"session_id": "hook-1", "cwd": str(tmp_path), "prompt": "Fix CSV parser"}

    assert adapter.run("UserPromptSubmit", "claude-code", payload) == 0
    capsys.readouterr()
    assert adapter.run(
        "PostToolUse",
        "claude-code",
        {
            **payload,
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest tests/test_parser.py"},
            "tool_response": {"output": "1 failed, 2 passed", "exit_code": 1},
        },
    ) == 0

    fresh = MemoryRuntime(db)
    context = fresh.prepare_work(
        WorkPrepareRequest(scope=tmp_path.name, goal="Fix CSV parser again", files=["tests/test_parser.py"])
    )

    assert "Prior failure" in context.workspace.context_packet
    assert "1 failed, 2 passed" in context.workspace.context_packet


def test_hook_drops_read_only_and_routine_tools(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Investigate recall", "cwd": str(tmp_path)})
    baseline = adapter.runtime.db.query("SELECT COUNT(*) AS c FROM work_events")[0]["c"]

    read_only = [
        ("Read", {"file_path": "server/engram/db.py"}, {"output": "x" * 400}),
        ("Grep", {"pattern": "def "}, {"output": "many matches"}),
        ("Glob", {"pattern": "**/*.py"}, {"output": "a list of files"}),
        ("LS", {"path": "."}, {"output": "directory listing"}),
        ("TodoWrite", {"todos": []}, {"output": "ok"}),
    ]
    for tool, tool_input, tool_response in read_only:
        assert adapter.run(
            "PostToolUse",
            "claude-code",
            {"session_id": "s1", "cwd": str(tmp_path), "tool_name": tool, "tool_input": tool_input, "tool_response": tool_response},
        ) == 0

    # PreToolUse is never captured (no result yet, would double count on PostToolUse).
    assert adapter.run(
        "PreToolUse",
        "claude-code",
        {"session_id": "s1", "cwd": str(tmp_path), "tool_name": "Edit", "tool_input": {"file_path": "x.py"}},
    ) == 0
    # A command that ran clean carries no failure/decision/test signal.
    assert adapter.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "ls -la"},
            "tool_response": {"output": "total 0", "exit_code": 0},
        },
    ) == 0

    after = adapter.runtime.db.query("SELECT COUNT(*) AS c FROM work_events")[0]["c"]
    assert after == baseline


def test_hook_edit_logs_touched_file_without_recall_noise(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Edit the recall module", "cwd": str(tmp_path)})

    assert adapter.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "tool_name": "Edit",
            "tool_input": {"file_path": "server/engram/RecallService.py"},
            "tool_response": {"output": "EditApplied SomeClassName AnotherToken"},
        },
    ) == 0

    # The edit is logged as a work_event with the touched file preserved as metadata...
    rows = adapter.runtime.db.query("SELECT files_json FROM work_events WHERE kind = 'file_referenced'")
    assert rows
    assert "RecallService.py" in rows[0]["files_json"]
    # ...but it mints no recallable EPISODE/FILE/ENTITY noise from the tool dump.
    memories = adapter.runtime.list_memories(tmp_path.name, status="all")
    assert not any(
        token in memory.content
        for memory in memories
        for token in ("RecallService", "SomeClassName", "AnotherToken", "EditApplied")
    )


def test_hook_classifier_failure_dominates_pass_summary() -> None:
    adapter = HookAdapter(":memory:")

    kind = adapter._kind_for_tool(
        "PostToolUse",
        "Bash",
        {"command": "uv run pytest -q"},
        {"output": "1 failed, 42 passed in 1.20s", "exit_code": 0},
    )

    assert kind == WorkEventKind.TEST_FAILED


def test_hook_classifier_scans_output_tail_not_clipped_head() -> None:
    adapter = HookAdapter(":memory:")
    long_log = "collected 50 items\n" + ("." * 6000) + "\n1 failed, 49 passed in 3.40s"

    kind = adapter._kind_for_tool("PostToolUse", "Bash", {"command": "uv run pytest"}, {"output": long_log})

    assert kind == WorkEventKind.TEST_FAILED


def test_hook_redacts_secrets_from_captured_content(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Deploy service", "cwd": str(tmp_path)})

    # Assembled at runtime so the literal secrets never appear in source (and
    # never trip the repo secret scanner) while still exercising redaction.
    planted_key = "sk-" + "ABCDEFGHIJKLMNOP" + "1234567890"
    planted_aws = "AKIA" + "IOSFODNN7EXAMPLE"
    assert adapter.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": f"deploy --token={planted_key}"},
            "tool_response": {"output": f"Using AWS key {planted_aws} and token {planted_key}\n1 failed, 2 passed", "exit_code": 1},
        },
    ) == 0

    contents = [memory.content for memory in adapter.runtime.list_memories(tmp_path.name, status="all")]
    contents += [row["content"] for row in adapter.runtime.db.query("SELECT content FROM events")]
    contents += [row["content"] for row in adapter.runtime.db.query("SELECT content FROM work_events")]
    blob = "\n".join(contents)

    assert planted_key not in blob
    assert planted_aws not in blob
    assert "[REDACTED]" in blob
    # The failure signal itself must survive redaction so the lesson is still learned.
    assert "1 failed, 2 passed" in blob


def test_hook_run_tolerates_non_dict_payload() -> None:
    adapter = HookAdapter(":memory:")

    assert adapter.run("PostToolUse", "claude-code", None) == 0
    assert adapter.run("PostToolUse", "claude-code", "not-json") == 0


def test_hook_classifier_zero_failed_is_a_pass() -> None:
    adapter = HookAdapter(":memory:")

    # A green run that reports a zero failure count must not be read as a failure.
    assert adapter._kind_for_tool(
        "PostToolUse", "Bash", {"command": "npm test"}, {"output": "Tests: 0 failed, 50 passed, 50 total", "exit_code": 0}
    ) == WorkEventKind.TEST_PASSED
    assert adapter._kind_for_tool(
        "PostToolUse", "Bash", {"command": "uv run pytest -q"}, {"output": "50 passed, 0 failed in 2.0s", "exit_code": 0}
    ) == WorkEventKind.TEST_PASSED


def test_hook_classifier_non_test_command_text_is_command_run() -> None:
    adapter = HookAdapter(":memory:")

    # "failed"/"passed" appearing in non-test command output must not be read as a test result.
    assert adapter._kind_for_tool(
        "PostToolUse", "Bash", {"command": "git log --oneline"}, {"output": "abc123 fix 3 failed retries", "exit_code": 0}
    ) == WorkEventKind.COMMAND_RUN
    assert adapter._kind_for_tool(
        "PostToolUse", "Bash", {"command": "eslint ."}, {"output": "5 checks passed", "exit_code": 0}
    ) == WorkEventKind.COMMAND_RUN


def test_hook_drops_successful_command_without_exit_code(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Work", "cwd": str(tmp_path)})
    baseline = adapter.runtime.db.query("SELECT COUNT(*) AS c FROM work_events")[0]["c"]

    # Real provider payloads often omit an integer exit code; a clean command
    # must still be dropped (the filter must not degrade to a no-op).
    assert adapter.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "git status"},
            "tool_response": {"output": "nothing to commit, working tree clean"},
        },
    ) == 0

    assert adapter.runtime.db.query("SELECT COUNT(*) AS c FROM work_events")[0]["c"] == baseline


def test_hook_captures_failed_command_via_failure_text_without_exit_code(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    adapter = HookAdapter(":memory:")
    adapter.run("UserPromptSubmit", "claude-code", {"session_id": "s1", "prompt": "Run tests", "cwd": str(tmp_path)})

    adapter.run(
        "PostToolUse",
        "claude-code",
        {
            "session_id": "s1",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest"},
            "tool_response": {"output": "2 failed, 3 passed"},
        },
    )

    assert any("pytest" in memory.content for memory in adapter.runtime.error_book(tmp_path.name))


def test_deliberate_record_redacts_secrets() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="demo", goal="Note credentials", agent="codex"))
    token = "sk-" + "ABCDEFGHIJKLMNOP" + "1234567890"

    response = mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.DECISION_MADE,
            content=f"Decision: rotate the leaked key {token} immediately.",
        )
    )

    # Deliberate engram_record path must scrub secrets from minted memories AND work_events.
    assert all(token not in memory.content for memory in response.memories)
    assert all(token not in row["content"] for row in mem.db.query("SELECT content FROM work_events"))
    assert any("[REDACTED]" in memory.content for memory in response.memories)


def test_redact_secrets_covers_known_pattern_gaps() -> None:
    from engram.common import redact_secrets

    # Unterminated quote must still redact (no closing-quote backreference).
    assert "hunter2longsecret" not in redact_secrets('--password="hunter2longsecret')
    # A password containing '@' inside a connection string.
    assert "p@ssw0rd" not in redact_secrets("postgres://user:p@ssw0rd@host:5432/db")
    # GitHub fine-grained PAT.
    pat = "github_pat_" + "1A" * 15
    assert pat not in redact_secrets(f"export GH={pat}")
    # Bearer keyword casing is preserved.
    assert "bearer [REDACTED]" in redact_secrets("authorization: bearer abcdef123456ghijkl")
    # Ordinary prose is NOT over-redacted.
    assert redact_secrets("password: required for the admin endpoint") == "password: required for the admin endpoint"
    # High-confidence formats still caught (assembled to avoid the repo secret scanner).
    assert ("AKIA" + "IOSFODNN7EXAMPLE") not in redact_secrets("aws key AKIA" + "IOSFODNN7EXAMPLE found")
