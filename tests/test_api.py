from __future__ import annotations

from fastapi.testclient import TestClient

from mem.app import create_app


def test_api_observe_think_trace(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("MEM_DB_PATH", str(tmp_path / "mem.sqlite3"))
    client = TestClient(create_app())

    observed = client.post(
        "/v1/observe",
        json={"scope": "api", "content": "Decision: API clients should call think before LLM requests."},
    )
    assert observed.status_code == 200

    thought = client.post(
        "/v1/think",
        json={"scope": "api", "goal": "How should API clients prepare context?", "budget_tokens": 500},
    )
    assert thought.status_code == 200
    body = thought.json()
    assert "API clients should call think" in body["context_packet"]

    trace = client.get(f"/v1/trace/{body['trace_id']}")
    assert trace.status_code == 200
    assert trace.json()["trace"]["selected_ids"]


def test_api_work_flow_and_wiki(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("MEM_DB_PATH", str(tmp_path / "mem.sqlite3"))
    client = TestClient(create_app())

    started = client.post(
        "/v1/work/start",
        json={"scope": "repo/mem", "goal": "Change recall query", "agent": "cline"},
    )
    assert started.status_code == 200
    session_id = started.json()["session_id"]

    recorded = client.post(
        "/v1/work/event",
        json={
            "session_id": session_id,
            "kind": "test_failed",
            "content": "Changing graph recall failed because link type column shadowed memory type.",
            "files": ["server/mem/service.py"],
            "tests": ["tests/test_runtime.py"],
        },
    )
    assert recorded.status_code == 200

    prepared = client.post(
        "/v1/work/prepare",
        json={"scope": "repo/mem", "goal": "Edit graph recall query", "files": ["server/mem/service.py"]},
    )
    assert prepared.status_code == 200
    assert "Prior failure" in prepared.json()["workspace"]["context_packet"]

    slept = client.post("/v1/sleep", json={"scope": "repo/mem"})
    assert slept.status_code == 200

    wiki = client.get("/v1/wiki", params={"scope": "repo/mem"})
    assert wiki.status_code == 200
    assert "error-book.md" in wiki.json()


def test_api_memory_inspect_update_audit_and_structured_error_book(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("MEM_DB_PATH", str(tmp_path / "mem.sqlite3"))
    client = TestClient(create_app())

    observed = client.post(
        "/v1/observe",
        json={"scope": "api", "content": "Decision: Mem API memories can be inspected."},
    )
    assert observed.status_code == 200
    memory_id = next(memory["id"] for memory in observed.json()["memories"] if memory["type"] == "decision")

    inspected = client.get(f"/v1/memories/{memory_id}")
    assert inspected.status_code == 200
    assert inspected.json()["evidence_class"] == "user_stated"

    updated = client.patch(
        f"/v1/memories/{memory_id}",
        json={"action": "pin", "actor": "test", "reason": "api coverage"},
    )
    assert updated.status_code == 200
    assert updated.json()["pinned"] is True

    audit = client.get("/v1/audit", params={"memory_id": memory_id})
    assert audit.status_code == 200
    assert any(entry["action"] == "pin" for entry in audit.json())

    structured = client.get("/v1/error-book", params={"scope": "api", "mode": "structured"})
    assert structured.status_code == 200


def test_api_lessons_inbox_eval_setup_and_replay(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("MEM_DB_PATH", str(tmp_path / "mem.sqlite3"))
    client = TestClient(create_app())

    started = client.post(
        "/v1/work/start",
        json={"scope": "repo/mem", "goal": "Fix hook failure", "agent": "codex"},
    )
    session_id = started.json()["session_id"]
    failed = client.post(
        "/v1/work/event",
        json={
            "session_id": session_id,
            "kind": "test_failed",
            "content": "Hook failed because session state was missing.",
            "files": ["server/mem/hook_adapter.py"],
        },
    )
    assert failed.status_code == 200

    lessons = client.get("/v1/lessons", params={"scope": "repo/mem"})
    assert lessons.status_code == 200
    assert lessons.json()

    observed = client.post(
        "/v1/observe",
        json={"scope": "repo/mem", "kind": "assistant", "actor": "assistant", "content": "Maybe UnknownThing matters."},
    )
    assert observed.status_code == 200
    inbox = client.get("/v1/inbox", params={"scope": "repo/mem"})
    assert inbox.status_code == 200
    assert inbox.json()

    approved = client.patch(
        f"/v1/inbox/{inbox.json()[0]['id']}",
        json={"action": "approve", "actor": "test", "reason": "api coverage"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"

    eval_run = client.post("/v1/evals/run", json={"scope": "repo/mem", "name": "api"})
    assert eval_run.status_code == 200
    assert eval_run.json()["metrics"]

    setup = client.post("/v1/setup", json={"agent": "claude", "dry_run": True})
    assert setup.status_code == 200
    assert setup.json()["files"]

    doctor = client.get("/v1/doctor")
    assert doctor.status_code == 200

    replay = client.get("/v1/replay/export", params={"scope": "repo/mem"})
    assert replay.status_code == 200
    replayed = client.post("/v1/replay/run", json=replay.json())
    assert replayed.status_code == 200
    assert replayed.json()["events_replayed"] >= 1
