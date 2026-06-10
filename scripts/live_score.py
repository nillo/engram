from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCOPE = "live/score"
HOOK_SCOPE = "live/hook-score"
DEMO_FILE = "server/engram/recall_service.py"
DEMO_SYMBOL = "RecallService._expand_graph"


def main() -> int:
    command = ["uv", "run", "engram"]
    with tempfile.TemporaryDirectory(prefix="engram-live-score-") as tmp:
        temp = Path(tmp)
        db = temp / "score.sqlite3"
        replay_db = temp / "replay.sqlite3"
        replay_path = temp / "replay.json"

        def mem(*args: str) -> Any:
            return run_json([*command, "--db", str(db), *args])

        def replay_mem(*args: str) -> Any:
            return run_json([*command, "--db", str(replay_db), *args])

        started = mem("work", "start", "Fix streaming recall regression", "--scope", SCOPE, "--agent", "claude-code")
        session_id = started["session_id"]

        mem(
            "work",
            "record",
            session_id,
            "test_failed",
            "Streaming recall failed because activation reused a stale graph edge and repeated a prior SQL alias mistake.",
            "--file",
            DEMO_FILE,
            "--symbol",
            DEMO_SYMBOL,
            "--command",
            "uv run pytest -q",
            "--test",
            "tests/test_runtime.py",
        )
        mem(
            "work",
            "record",
            session_id,
            "approach_rejected",
            "Do not fix recall by indexing the whole codebase; Engram should store experience tags only.",
            "--file",
            DEMO_FILE,
        )
        mem(
            "work",
            "finish",
            session_id,
            "Fixed recall by using explicit link_type metadata, preserved no-code-indexing behavior, and verified pytest.",
            "--file",
            DEMO_FILE,
            "--test",
            "tests/test_runtime.py",
        )
        mem(
            "observe",
            "Maybe StreamShadowMemory exists.",
            "--scope",
            SCOPE,
            "--kind",
            "assistant",
            "--actor",
            "assistant",
        )
        mem("observe", "Fact: Banana dashboards are unrelated decoy memories.", "--scope", SCOPE)
        stale = mem("observe", "Decision: stale graph edges should always be reused.", "--scope", SCOPE)
        for memory in stale["memories"]:
            if "stale graph edges should always be reused" in memory["content"]:
                mem("memory", memory["id"], "--action", "contradict", "--target-memory-id", memory["id"])

        lessons = mem("lessons", "--scope", SCOPE)
        prepare = mem(
            "work",
            "prepare",
            "Fix streaming recall without repeating SQL alias bug",
            "--scope",
            SCOPE,
            "--file",
            DEMO_FILE,
            "--symbol",
            DEMO_SYMBOL,
            "--budget",
            "1400",
        )
        eval_run = mem("eval", "run", "--scope", SCOPE, "--name", "live-score")
        inbox = mem("inbox", "--scope", SCOPE)
        error_book = mem("error-book", "--scope", SCOPE, "--mode", "structured")
        doctor = mem("doctor")
        integrity = mem("integrity", "verify", "--scope", SCOPE)
        replay = mem("replay", "export", "--scope", SCOPE)
        replay_path.write_text(json.dumps(replay), encoding="utf-8")
        replayed = replay_mem("replay", "run", str(replay_path))

        # Hook scenario: speak-once injection + reactive anti-repeat card.
        hook_db = temp / "hook.sqlite3"

        def hook(event: str, payload: dict[str, Any]) -> str:
            return run_hook(
                ["uv", "run", "engram-hook", event, "--agent", "claude-code", "--db", str(hook_db)],
                payload,
            )

        seeded = run_json(
            [*command, "--db", str(hook_db), "work", "start", "Stabilize payment webhook", "--scope", HOOK_SCOPE, "--agent", "claude-code"]
        )
        run_json(
            [
                *command,
                "--db",
                str(hook_db),
                "work",
                "record",
                seeded["session_id"],
                "approach_rejected",
                "Do not retry the flaky payment webhook timeout test without exponential backoff.",
            ]
        )
        prompt_payload = {"session_id": "hook-live", "prompt": "Fix the flaky payment webhook timeout test"}
        hook_first = hook("UserPromptSubmit", prompt_payload)
        hook_second = hook("UserPromptSubmit", prompt_payload)
        failure_payload = {
            "session_id": "hook-live",
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest tests/test_payment.py -q"},
            "tool_response": {
                "output": "flaky payment webhook timeout test failed; retry needs exponential backoff\n1 failed in 0.3s",
                "exit_code": 1,
            },
        }
        hook_card = hook("PostToolUse", failure_payload)
        hook_card_repeat = hook("PostToolUse", failure_payload)

        packet = prepare["workspace"]["context_packet"]
        metrics = {metric["name"]: metric["value"] for metric in eval_run["metrics"]}
        checks = [
            ("lesson_created", len(lessons) >= 1, 10),
            ("lesson_in_prepare_packet", "# Lessons" in packet, 10),
            ("prior_failure_recalled", "SQL alias" in packet or "alias mistake" in packet, 10),
            ("rejected_approach_recalled", "Do not fix recall by indexing the whole codebase" in packet, 10),
            ("source_tags_preserved", DEMO_FILE in packet and DEMO_SYMBOL in packet, 8),
            ("structured_error_book_cli", has_structured_error_book(error_book), 12),
            ("lesson_recall_eval", metrics.get("lesson_recall_rate", 0) >= 1, 10),
            ("precision_eval", metrics.get("precision_at_k", 0) > 0, 8),
            ("decoy_contamination_eval", metrics.get("decoy_contamination_rate", 1) == 0, 8),
            ("stale_suppression_eval", metrics.get("stale_suppression_rate", 0) >= 1, 8),
            ("inbox_quarantine", len(inbox) >= 1, 10),
            ("doctor_counts", doctor.get("lessons", 0) >= 1 and doctor.get("pending_inbox", 0) >= 1, 6),
            ("integrity_ok", integrity.get("status") == "ok", 8),
            ("replay_works", replayed.get("events_replayed", 0) >= 1, 6),
            ("hook_first_prompt_injects", "payment webhook" in hook_first, 6),
            ("hook_second_prompt_silent", hook_second.strip() == "", 8),
            ("hook_reactive_card_known_failure", is_reactive_card(hook_card, "exponential backoff"), 8),
            ("hook_repeat_failure_silent", hook_card_repeat.strip() == "", 6),
        ]

        earned = sum(points for _, passed, points in checks if passed)
        total = sum(points for _, _, points in checks)
        result = {
            "score": round((earned / total) * 100),
            "earned": earned,
            "total": total,
            "checks": [{"name": name, "pass": passed, "points": points} for name, passed, points in checks],
            "counts": {
                "lessons": len(lessons),
                "inbox": len(inbox),
                "replayed": replayed.get("events_replayed", 0),
                "error_book": len(error_book),
                "integrity": integrity.get("status"),
            },
            "metrics": metrics,
            "packet_preview": packet[:1200],
        }
        print(json.dumps(result, indent=2))
        return 0 if earned == total else 1


def has_structured_error_book(entries: list[dict[str, Any]]) -> bool:
    return any(
        entry.get("fix")
        and "Fixed recall" in entry["fix"]
        and entry.get("proof_test") == "tests/test_runtime.py"
        for entry in entries
    )


def is_reactive_card(stdout: str, expected_fragment: str) -> bool:
    try:
        payload = json.loads(stdout.strip())
    except (json.JSONDecodeError, ValueError):
        return False
    context = (payload.get("hookSpecificOutput") or {}).get("additionalContext") or ""
    return "known failure" in context and expected_fragment in context


def run_hook(command: list[str], payload: dict[str, Any]) -> str:
    completed = subprocess.run(
        command,
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        input=json.dumps(payload),
        env={**os.environ, "ENGRAM_SCOPE": HOOK_SCOPE},
    )
    if completed.returncode != 0:
        sys.stderr.write(completed.stderr)
        sys.stderr.write(completed.stdout)
        raise SystemExit(completed.returncode)
    return completed.stdout


def run_json(command: list[str]) -> Any:
    completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=False)
    if completed.returncode != 0:
        sys.stderr.write(completed.stderr)
        sys.stderr.write(completed.stdout)
        raise SystemExit(completed.returncode)
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"command did not return JSON: {' '.join(command)}\n{completed.stdout}") from exc


if __name__ == "__main__":
    raise SystemExit(main())
