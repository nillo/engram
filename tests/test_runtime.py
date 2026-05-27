from __future__ import annotations

import json
import sys
import threading
import time

from engram.context import RuntimeContext
from engram.cli import main as cli_main
from engram.embedding import HashEmbedding
from engram.models import (
    EventKind,
    EvidenceClass,
    EvalRunRequest,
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
from engram.tool_registry import COMMANDS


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

    assert "engram 0.8.0" in capsys.readouterr().out


def test_runtime_is_split_into_focused_services() -> None:
    from pathlib import Path

    service_lines = Path("server/engram/service.py").read_text(encoding="utf-8").splitlines()

    assert len(service_lines) < 80
    assert Path("server/engram/recall_service.py").exists()
    assert Path("server/engram/lifecycle_service.py").exists()
    assert Path("server/engram/storage_service.py").exists()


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
    assert "engram_prepare" in agents
    assert not (tmp_path / "CLAUDE.md").exists()
    assert not (tmp_path / "OPENCODE.md").exists()
    assert not (tmp_path / "CLINE.md").exists()


def test_setup_apply_explicit_agent_writes_that_agent_file(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    mem = runtime()

    plan = mem.setup_plan(SetupRequest(agent="claude", dry_run=False))

    assert plan.applied_files == ["CLAUDE.md"]
    claude = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert "Engram Memory Instructions for Claude Code" in claude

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

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "avoid repeating graph recall SQL alias bugs" in output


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
