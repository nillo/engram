from __future__ import annotations

from fastapi.testclient import TestClient

from engram.app import create_app


def test_api_observe_think_trace(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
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
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    client = TestClient(create_app())

    started = client.post(
        "/v1/work/start",
        json={"scope": "repo/engram", "goal": "Change recall query", "agent": "cline"},
    )
    assert started.status_code == 200
    session_id = started.json()["session_id"]

    recorded = client.post(
        "/v1/work/event",
        json={
            "session_id": session_id,
            "kind": "test_failed",
            "content": "Changing graph recall failed because link type column shadowed memory type.",
            "files": ["server/engram/service.py"],
            "tests": ["tests/test_runtime.py"],
        },
    )
    assert recorded.status_code == 200

    prepared = client.post(
        "/v1/work/prepare",
        json={"scope": "repo/engram", "goal": "Edit graph recall query", "files": ["server/engram/service.py"]},
    )
    assert prepared.status_code == 200
    assert "Prior failure" in prepared.json()["workspace"]["context_packet"]

    slept = client.post("/v1/sleep", json={"scope": "repo/engram"})
    assert slept.status_code == 200

    wiki = client.get("/v1/wiki", params={"scope": "repo/engram"})
    assert wiki.status_code == 200
    assert "error-book.md" in wiki.json()


def test_api_memory_inspect_update_audit_and_structured_error_book(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    client = TestClient(create_app())

    observed = client.post(
        "/v1/observe",
        json={"scope": "api", "content": "Decision: Engram API memories can be inspected."},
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
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    client = TestClient(create_app())

    started = client.post(
        "/v1/work/start",
        json={"scope": "repo/engram", "goal": "Fix hook failure", "agent": "codex"},
    )
    session_id = started.json()["session_id"]
    failed = client.post(
        "/v1/work/event",
        json={
            "session_id": session_id,
            "kind": "test_failed",
            "content": "Hook failed because session state was missing.",
            "files": ["server/engram/hook_adapter.py"],
        },
    )
    assert failed.status_code == 200

    lessons = client.get("/v1/lessons", params={"scope": "repo/engram"})
    assert lessons.status_code == 200
    assert lessons.json()
    onboard = client.get("/v1/onboard", params={"scope": "repo/engram"})
    assert onboard.status_code == 200
    assert onboard.json()["lessons"]
    fragility = client.get("/v1/fragility", params={"scope": "repo/engram", "file": "server/engram/hook_adapter.py"})
    assert fragility.status_code == 200
    assert fragility.json()["items"]
    exported = client.post("/v1/lessons/export", json={"scope": "repo/engram"})
    assert exported.status_code == 200
    pack_path = tmp_path / "api-lessons.engram.json"
    pack_path.write_text(exported.text, encoding="utf-8")
    imported = client.post("/v1/lessons/import", json={"scope": "repo/imported", "path": str(pack_path)})
    assert imported.status_code == 200
    assert imported.json()["status"] == "raw"

    observed = client.post(
        "/v1/observe",
        json={"scope": "repo/engram", "kind": "assistant", "actor": "assistant", "content": "Maybe UnknownThing matters."},
    )
    assert observed.status_code == 200
    inbox = client.get("/v1/inbox", params={"scope": "repo/engram"})
    assert inbox.status_code == 200
    assert inbox.json()

    approved = client.patch(
        f"/v1/inbox/{inbox.json()[0]['id']}",
        json={"action": "approve", "actor": "test", "reason": "api coverage"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"

    eval_run = client.post("/v1/evals/run", json={"scope": "repo/engram", "name": "api"})
    assert eval_run.status_code == 200
    assert eval_run.json()["metrics"]

    benchmark = client.post("/v1/benchmarks/run", json={"scope": "bench/api", "size": 1})
    assert benchmark.status_code == 200
    assert benchmark.json()["size"] == 1

    project = client.get("/v1/projects/current")
    assert project.status_code == 200
    assert project.json()["project_name"]

    embeddings = client.post("/v1/embeddings/rebuild", params={"scope": "repo/engram"})
    assert embeddings.status_code == 200
    assert embeddings.json()["embedding"]["provider"] == "hash"

    setup = client.post("/v1/setup", json={"agent": "claude", "dry_run": True})
    assert setup.status_code == 200
    assert setup.json()["files"]

    doctor = client.get("/v1/doctor")
    assert doctor.status_code == 200
    assert doctor.json()["name"] == "Engram"
    assert doctor.json()["embedding"]["provider"] == "hash"

    integrity = client.get("/v1/integrity/verify", params={"scope": "repo/engram"})
    assert integrity.status_code == 200
    assert integrity.json()["status"] == "ok"

    replay = client.get("/v1/replay/export", params={"scope": "repo/engram"})
    assert replay.status_code == 200
    replayed = client.post("/v1/replay/run", json=replay.json())
    assert replayed.status_code == 200
    assert replayed.json()["events_replayed"] >= 1


def test_api_hardening_auth_rate_limit_cors_and_setup_gate(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    monkeypatch.setenv("ENGRAM_API_TOKEN", "secret")
    monkeypatch.setenv("ENGRAM_RATE_LIMIT_PER_MINUTE", "1")
    monkeypatch.setenv("ENGRAM_CORS_ORIGINS", "http://localhost:5173")
    monkeypatch.delenv("ENGRAM_TRUSTED_SETUP", raising=False)
    client = TestClient(create_app())

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    ready_without_token = client.get("/ready")
    assert ready_without_token.status_code == 401

    preflight = client.options(
        "/v1/observe",
        headers={
            "origin": "http://localhost:5173",
            "access-control-request-method": "POST",
            "access-control-request-headers": "authorization,content-type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:5173"

    unauthorized = client.post("/v1/observe", json={"scope": "api", "content": "Decision: auth is required."})
    assert unauthorized.status_code == 401

    authorized = client.post(
        "/v1/observe",
        json={"scope": "api", "content": "Decision: authorized requests can write."},
        headers={"authorization": "Bearer secret"},
    )
    assert authorized.status_code == 200

    limited = client.post(
        "/v1/think",
        json={"scope": "api", "goal": "Will the rate limit fire?"},
        headers={"authorization": "Bearer secret"},
    )
    assert limited.status_code == 429

    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "setup.sqlite3"))
    monkeypatch.setenv("ENGRAM_RATE_LIMIT_PER_MINUTE", "0")
    setup_client = TestClient(create_app())
    blocked_setup = setup_client.post(
        "/v1/setup",
        json={"agent": "codex", "dry_run": False, "target_dir": str(tmp_path)},
        headers={"authorization": "Bearer secret"},
    )
    assert blocked_setup.status_code == 403
    assert not (tmp_path / "AGENTS.md").exists()


def test_api_ready_and_security_headers(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    monkeypatch.setenv("ENGRAM_API_TOKEN", "secret")
    monkeypatch.setenv("ENGRAM_RATE_LIMIT_PER_MINUTE", "0")
    client = TestClient(create_app())

    ready = client.get("/ready", headers={"authorization": "Bearer secret"})

    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ok"
    assert body["integrity"] == "ok"
    assert ready.headers["x-content-type-options"] == "nosniff"
    assert ready.headers["cache-control"] == "no-store"


def test_api_trusted_setup_rejects_target_outside_allowed_roots(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ENGRAM_DB_PATH", str(tmp_path / "engram.sqlite3"))
    monkeypatch.setenv("ENGRAM_API_TOKEN", "secret")
    monkeypatch.setenv("ENGRAM_TRUSTED_SETUP", "1")
    outside = tmp_path / "outside"
    outside.mkdir()
    client = TestClient(create_app())

    blocked = client.post(
        "/v1/setup",
        json={"agent": "codex", "dry_run": False, "target_dir": str(outside)},
        headers={"authorization": "Bearer secret"},
    )

    assert blocked.status_code == 400
    assert not (outside / "AGENTS.md").exists()


def test_team_mode_requires_token_and_explicit_db(monkeypatch) -> None:
    monkeypatch.setenv("ENGRAM_SERVER_MODE", "team")
    monkeypatch.delenv("ENGRAM_API_TOKEN", raising=False)
    monkeypatch.delenv("ENGRAM_DB_PATH", raising=False)

    try:
        create_app()
    except RuntimeError as exc:
        assert "ENGRAM_API_TOKEN" in str(exc)
    else:
        raise AssertionError("team mode should require token")
