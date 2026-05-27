from __future__ import annotations

import json
import sys

from mem.cli import main as cli_main
from mem.models import (
    EvalRunRequest,
    LifecycleState,
    MemoryCandidate,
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
from mem.hook_adapter import HookAdapter
from mem.mcp_server import McpServer
from mem.service import MemoryRuntime


def runtime() -> MemoryRuntime:
    return MemoryRuntime(":memory:")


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


def test_cli_work_record_does_not_shadow_top_level_command(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "mem.sqlite3"
    monkeypatch.setattr(sys, "argv", ["mem", "--db", str(db), "work", "start", "Fix CLI", "--scope", "cli"])
    cli_main()
    started = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "mem",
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
    db = tmp_path / "mem.sqlite3"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "mem",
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

    monkeypatch.setattr(sys, "argv", ["mem", "--db", str(db), "inbox", "--scope", "cli"])
    cli_main()
    inbox = json.loads(capsys.readouterr().out)

    assert inbox


def test_cli_error_book_returns_flat_and_structured_entries(monkeypatch, tmp_path, capsys) -> None:
    db = tmp_path / "mem.sqlite3"
    monkeypatch.setattr(
        sys,
        "argv",
        ["mem", "--db", str(db), "work", "start", "Fix recall", "--scope", "cli", "--agent", "codex"],
    )
    cli_main()
    started = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "mem",
            "--db",
            str(db),
            "work",
            "record",
            started["session_id"],
            "test_failed",
            "Recall failed because lifecycle state was ignored.",
            "--file",
            "server/mem/service.py",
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
            "mem",
            "--db",
            str(db),
            "work",
            "finish",
            started["session_id"],
            "Fixed recall by filtering active and reinforced lifecycle states.",
            "--file",
            "server/mem/service.py",
            "--test",
            "tests/test_runtime.py",
        ],
    )
    cli_main()
    capsys.readouterr()

    monkeypatch.setattr(sys, "argv", ["mem", "--db", str(db), "error-book", "--scope", "cli"])
    cli_main()
    flat = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        sys,
        "argv",
        ["mem", "--db", str(db), "error-book", "--scope", "cli", "--mode", "structured"],
    )
    cli_main()
    structured = json.loads(capsys.readouterr().out)

    assert any("Recall failed" in item["content"] for item in flat)
    assert any(item["fix"] and "Fixed recall" in item["fix"] for item in structured)
    assert any(item["proof_test"] == "tests/test_runtime.py" for item in structured)


def test_observe_extracts_typed_memories() -> None:
    mem = runtime()
    result = mem.observe(ObservedEvent(scope="demo", content="Remember: I prefer concise engineering plans for Mem decisions."))

    types = {memory.type.value for memory in result.memories}
    assert "episode" in types
    assert "preference" in types
    assert "entity" in types


def test_think_recalls_preference_without_full_history() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="Remember: I prefer concise engineering plans for Mem decisions."))

    workspace = mem.think(ThinkRequest(scope="demo", goal="How should I write the next engineering plan?", budget_tokens=400))

    assert "prefer concise engineering plans" in workspace.context_packet
    assert workspace.trace_id
    assert len(workspace.memories) >= 1


def test_think_surfaces_decision_and_open_loop() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="Decision: Mem v1 uses deterministic activation before learned policies."))
    mem.observe(ObservedEvent(scope="demo", content="Next we should benchmark graph activation against vector-only recall."))

    workspace = mem.think(ThinkRequest(scope="demo", goal="What should we build next for Mem?", budget_tokens=600))

    assert "deterministic activation" in workspace.context_packet
    assert "benchmark graph activation" in workspace.context_packet


def test_graph_expansion_recalls_related_entity_context() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="RepoRecall is related to repository memory and code retrieval."))
    mem.observe(ObservedEvent(scope="demo", content="Mem should not be confused with RepoRecall, but can learn from its recall patterns."))

    workspace = mem.think(ThinkRequest(scope="demo", goal="What context exists around RepoRecall?", budget_tokens=700))

    assert "RepoRecall" in workspace.context_packet
    assert any("graph:" in reason for item in workspace.memories for reason in item.reasons)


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
    old = mem.observe(ObservedEvent(scope="demo", content="Decision: Mem should build a source code index.")).memories
    started = mem.start_work(WorkStartRequest(scope="demo", goal="Correct mission", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.USER_CORRECTION,
            content="Do not build a source code index inside Mem.",
        )
    )

    old_decision = next(memory for memory in old if memory.type == MemoryType.DECISION)
    updated = mem.get_memory(old_decision.id)
    workspace = mem.think(ThinkRequest(scope="demo", goal="Should Mem index code?", budget_tokens=700))

    assert updated is not None
    assert updated.status == LifecycleState.CONTRADICTED.value
    assert "Do not build a source code index" in workspace.context_packet
    assert "Decision: Mem should build a source code index" not in workspace.context_packet


def test_manual_memory_update_pins_and_audits() -> None:
    mem = runtime()
    memory = mem._insert_memory(
        MemoryCandidate(type=MemoryType.FACT, content="Mem audit controls are inspectable.", confidence=0.8, importance=0.7),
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
    started = mem.start_work(WorkStartRequest(scope="repo/mem", goal="Fix failure", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Recall failed because lifecycle state was ignored.",
            files=["server/mem/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )
    mem.finish_work(
        WorkFinishRequest(
            session_id=started.session_id,
            outcome="Fixed recall by filtering active and reinforced lifecycle states.",
            files=["server/mem/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )

    structured = mem.error_book("repo/mem", mode="structured")

    assert structured
    assert any(entry["fix"] and "Fixed recall" in entry["fix"] for entry in structured)
    assert any(entry["proof_test"] == "tests/test_runtime.py" for entry in structured)


def test_lesson_card_is_created_and_prioritized_in_prepare() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="repo/mem", goal="Fix alias failure", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Graph recall failed because link.type shadowed memory.type.",
            files=["server/mem/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )
    mem.finish_work(
        WorkFinishRequest(
            session_id=started.session_id,
            outcome="Use explicit SQL aliases for link_type and memory type.",
            files=["server/mem/service.py"],
            tests=["tests/test_runtime.py"],
        )
    )

    lessons = mem.list_lessons("repo/mem")
    context = mem.prepare_work(
        WorkPrepareRequest(scope="repo/mem", goal="Fix graph recall alias issue", files=["server/mem/service.py"])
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
    started = mem.start_work(WorkStartRequest(scope="repo/mem", goal="Fix repeated failure", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Hook failed because session file was missing.",
            files=["server/mem/hook_adapter.py"],
        )
    )

    run = mem.run_eval(EvalRunRequest(scope="repo/mem", name="unit"))
    setup = mem.setup_plan(SetupRequest(agent="claude"))
    replay = mem.export_replay("repo/mem")
    replayed = mem.run_replay(replay)

    assert any(metric.name == "lesson_count" for metric in run.metrics)
    assert "docs/integrations/claude-settings.mem.example.json" in setup.files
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
    assert "mem_prepare" in agents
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


def test_memory_intent_limits_context_packet() -> None:
    mem = runtime()
    mem.observe(ObservedEvent(scope="demo", content="Preference: use concise engineering prose."))
    mem.observe(ObservedEvent(scope="demo", content="Decision: keep Mem separate from RepoRecall."))
    mem.observe(ObservedEvent(scope="demo", content="Fact: RepoRecall indexes code, Mem stores experience."))
    mem.observe(ObservedEvent(scope="demo", content="Next we should test intent-aware recall."))

    full = mem.think(ThinkRequest(scope="demo", goal="How should Mem proceed?", intent=MemoryIntent.FULL, budget_tokens=900))
    working = mem.think(
        ThinkRequest(scope="demo", goal="How should Mem proceed?", intent=MemoryIntent.WORKING_ONLY, budget_tokens=900)
    )

    assert len(working.context_packet) < len(full.context_packet)
    assert "# Memory Intent\nworking_only" in working.context_packet


def test_work_memory_surfaces_prior_failure_warning() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="repo/mem", goal="Fix graph recall", agent="claude"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.TEST_FAILED,
            content="Graph recall failed because joined link.type shadowed memory.type.",
            files=["server/mem/service.py"],
            tests=["tests/test_runtime.py::test_graph_expansion_recalls_related_entity_context"],
        )
    )

    context = mem.prepare_work(
        WorkPrepareRequest(
            scope="repo/mem",
            goal="Modify graph recall query",
            files=["server/mem/service.py"],
            budget_tokens=900,
        )
    )

    assert "Prior failure" in context.workspace.context_packet
    assert "link.type shadowed memory.type" in context.workspace.context_packet
    assert context.warnings


def test_sleep_updates_wiki_and_error_book() -> None:
    mem = runtime()
    started = mem.start_work(WorkStartRequest(scope="repo/mem", goal="Improve tests", agent="codex"))
    mem.record_work_event(
        WorkEventRequest(
            session_id=started.session_id,
            kind=WorkEventKind.APPROACH_REJECTED,
            content="Do not build a source-code index inside Mem; reference file paths only.",
            files=["docs/architecture.md"],
        )
    )

    mem.sleep(SleepRequest(scope="repo/mem"))

    pages = mem.list_wiki_pages("repo/mem")
    error_book = mem.error_book("repo/mem")
    assert "error-book.md" in pages
    assert any("source-code index" in memory.content for memory in error_book)


def test_minimal_mcp_lists_tools(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("MEM_DB_PATH", str(tmp_path / "mem.sqlite3"))
    server = McpServer()
    response = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert response is not None
    tool_names = {tool["name"] for tool in response["result"]["tools"]}
    assert {
        "mem_observe",
        "mem_think",
        "mem_start",
        "mem_prepare",
        "mem_record",
        "mem_finish",
        "mem_lessons",
        "mem_inbox",
    }.issubset(tool_names)


def test_mcp_observe_think_and_note_quarantine(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("MEM_DB_PATH", str(tmp_path / "mem.sqlite3"))
    server = McpServer()

    call_mcp(
        server,
        "mem_observe",
        {
            "scope": "mcp",
            "kind": "user",
            "actor": "user",
            "content": "Decision: MCP clients should call observe for raw conversational facts.",
        },
    )
    thought = call_mcp(
        server,
        "mem_think",
        {"scope": "mcp", "goal": "How should MCP clients store raw conversational facts?", "budget_tokens": 900},
    )
    assert "MCP clients should call observe" in thought["context_packet"]

    call_mcp(
        server,
        "mem_observe",
        {
            "scope": "mcp",
            "kind": "assistant",
            "actor": "assistant",
            "content": "Maybe FragileMcpIdea exists.",
        },
    )
    raw_inbox = call_mcp(server, "mem_inbox", {"scope": "mcp"})
    assert raw_inbox
    assert any(item["reason"] == "raw inferred memory requires review" for item in raw_inbox)

    started = call_mcp(server, "mem_start", {"scope": "mcp-note", "goal": "Probe note handling", "agent": "codex"})
    note = call_mcp(
        server,
        "mem_record",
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
    note_inbox = call_mcp(server, "mem_inbox", {"scope": "mcp-note"})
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
