from __future__ import annotations

import argparse
import json
import sys

from .models import (
    EventKind,
    EvalRunRequest,
    MemoryIntent,
    MemoryMutationAction,
    MemoryPolicyMode,
    MemoryReviewAction,
    MemoryReviewUpdateRequest,
    MemoryUpdateRequest,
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
from .service import MemoryRuntime


def main() -> None:
    parser = argparse.ArgumentParser(prog="mem")
    parser.add_argument("--db", default=".mem/mem.sqlite3")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")

    observe = sub.add_parser("observe")
    observe.add_argument("content")
    observe.add_argument("--scope", default="global")
    observe.add_argument("--kind", choices=[kind.value for kind in EventKind], default=EventKind.USER.value)
    observe.add_argument("--actor", default="user")

    think = sub.add_parser("think")
    think.add_argument("goal")
    think.add_argument("--scope", default="global")
    think.add_argument("--budget", type=int, default=900)
    think.add_argument("--intent", choices=[intent.value for intent in MemoryIntent])

    sleep = sub.add_parser("sleep")
    sleep.add_argument("--scope", default="global")
    sleep.add_argument("--aggressive", action="store_true")

    trace = sub.add_parser("trace")
    trace.add_argument("trace_id")

    memories = sub.add_parser("memories")
    memories.add_argument("--scope", default="global")
    memories.add_argument("--type")
    memories.add_argument("--status", default="active")

    audit = sub.add_parser("audit")
    audit.add_argument("--scope")
    audit.add_argument("--memory-id")

    error_book = sub.add_parser("error-book")
    error_book.add_argument("--scope", default="global")
    error_book.add_argument("--mode", choices=["flat", "structured"], default="flat")

    memory = sub.add_parser("memory")
    memory.add_argument("memory_id")
    memory.add_argument("--action", choices=[action.value for action in MemoryMutationAction])
    memory.add_argument("--target-memory-id")
    memory.add_argument("--actor", default="cli")
    memory.add_argument("--reason", default="")

    lessons = sub.add_parser("lessons")
    lessons.add_argument("--scope", default="global")
    lessons.add_argument("--status", default="active")

    inbox = sub.add_parser("inbox")
    inbox.add_argument("--scope", default="global")
    inbox.add_argument("--status", default="pending")
    inbox.add_argument("--id")
    inbox.add_argument("--action", choices=[action.value for action in MemoryReviewAction])
    inbox.add_argument("--actor", default="cli")
    inbox.add_argument("--reason", default="")

    eval_parser = sub.add_parser("eval")
    eval_sub = eval_parser.add_subparsers(dest="eval_command", required=True)
    eval_run = eval_sub.add_parser("run")
    eval_run.add_argument("--scope", default="global")
    eval_run.add_argument("--name", default="default")

    setup = sub.add_parser("setup")
    setup.add_argument("agent", nargs="?", default="all", choices=["all", "claude", "codex", "opencode", "cline"])
    setup.add_argument("--apply", action="store_true")
    setup.add_argument("--policy", choices=[mode.value for mode in MemoryPolicyMode], default=MemoryPolicyMode.ASSIST.value)

    sub.add_parser("doctor")

    replay = sub.add_parser("replay")
    replay_sub = replay.add_subparsers(dest="replay_command", required=True)
    replay_export = replay_sub.add_parser("export")
    replay_export.add_argument("--scope", default="global")
    replay_run = replay_sub.add_parser("run")
    replay_run.add_argument("path", nargs="?")

    work = sub.add_parser("work")
    work_sub = work.add_subparsers(dest="work_command", required=True)

    work_start = work_sub.add_parser("start")
    work_start.add_argument("goal")
    work_start.add_argument("--scope", default="global")
    work_start.add_argument("--agent", default="cli")

    work_event = work_sub.add_parser("record")
    work_event.add_argument("session_id")
    work_event.add_argument("kind", choices=[kind.value for kind in WorkEventKind])
    work_event.add_argument("content")
    work_event.add_argument("--file", action="append", default=[])
    work_event.add_argument("--symbol", action="append", default=[])
    work_event.add_argument("--command", dest="commands", action="append", default=[])
    work_event.add_argument("--test", action="append", default=[])

    work_prepare = work_sub.add_parser("prepare")
    work_prepare.add_argument("goal")
    work_prepare.add_argument("--scope", default="global")
    work_prepare.add_argument("--file", action="append", default=[])
    work_prepare.add_argument("--symbol", action="append", default=[])
    work_prepare.add_argument("--budget", type=int, default=1200)
    work_prepare.add_argument("--intent", choices=[intent.value for intent in MemoryIntent])

    work_finish = work_sub.add_parser("finish")
    work_finish.add_argument("session_id")
    work_finish.add_argument("outcome")
    work_finish.add_argument("--failed", action="store_true")
    work_finish.add_argument("--risk")
    work_finish.add_argument("--file", action="append", default=[])
    work_finish.add_argument("--test", action="append", default=[])

    args = parser.parse_args()
    runtime = MemoryRuntime(args.db)

    if args.command == "init":
        print(json.dumps({"db": args.db, "status": "initialized"}, indent=2))
    elif args.command == "observe":
        result = runtime.observe(
            ObservedEvent(content=args.content, scope=args.scope, kind=EventKind(args.kind), actor=args.actor)
        )
        print(result.model_dump_json(indent=2))
    elif args.command == "think":
        result = runtime.think(
            ThinkRequest(
                goal=args.goal,
                scope=args.scope,
                budget_tokens=args.budget,
                intent=MemoryIntent(args.intent) if args.intent else None,
            )
        )
        print(result.model_dump_json(indent=2))
    elif args.command == "sleep":
        result = runtime.sleep(SleepRequest(scope=args.scope, aggressive=args.aggressive))
        print(result.model_dump_json(indent=2))
    elif args.command == "trace":
        result = runtime.get_trace(args.trace_id)
        print(json.dumps(result, indent=2))
    elif args.command == "memories":
        result = runtime.list_memories(scope=args.scope, memory_type=args.type, status=args.status)
        print(json.dumps([item.model_dump(mode="json") for item in result], indent=2))
    elif args.command == "audit":
        result = runtime.audit(scope=args.scope, memory_id=args.memory_id)
        print(json.dumps([item.model_dump(mode="json") for item in result], indent=2))
    elif args.command == "error-book":
        result = runtime.error_book(scope=args.scope, mode=args.mode)
        print(json.dumps([item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in result], indent=2))
    elif args.command == "memory":
        if args.action:
            result = runtime.update_memory(
                args.memory_id,
                MemoryUpdateRequest(
                    action=MemoryMutationAction(args.action),
                    actor=args.actor,
                    reason=args.reason,
                    target_memory_id=args.target_memory_id,
                ),
            )
        else:
            result = runtime.get_memory(args.memory_id)
        print(result.model_dump_json(indent=2) if hasattr(result, "model_dump_json") else json.dumps(result, indent=2))
    elif args.command == "lessons":
        result = runtime.list_lessons(scope=args.scope, status=args.status)
        print(json.dumps([item.model_dump(mode="json") for item in result], indent=2))
    elif args.command == "inbox":
        if args.id and args.action:
            result = runtime.update_inbox(
                args.id,
                MemoryReviewUpdateRequest(
                    action=MemoryReviewAction(args.action),
                    actor=args.actor,
                    reason=args.reason,
                ),
            )
            print(result.model_dump_json(indent=2))
        else:
            result = runtime.list_inbox(scope=args.scope, status=args.status)
            print(json.dumps([item.model_dump(mode="json") for item in result], indent=2))
    elif args.command == "eval" and args.eval_command == "run":
        result = runtime.run_eval(EvalRunRequest(scope=args.scope, name=args.name))
        print(result.model_dump_json(indent=2))
    elif args.command == "setup":
        result = runtime.setup_plan(
            SetupRequest(agent=args.agent, dry_run=not args.apply, policy_mode=MemoryPolicyMode(args.policy))
        )
        print(result.model_dump_json(indent=2))
    elif args.command == "doctor":
        print(json.dumps(runtime.doctor(), indent=2))
    elif args.command == "replay" and args.replay_command == "export":
        print(json.dumps(runtime.export_replay(args.scope), indent=2))
    elif args.command == "replay" and args.replay_command == "run":
        raw = sys.stdin.read() if not args.path else open(args.path, encoding="utf-8").read()
        print(json.dumps(runtime.run_replay(json.loads(raw)), indent=2))
    elif args.command == "work" and args.work_command == "start":
        result = runtime.start_work(WorkStartRequest(goal=args.goal, scope=args.scope, agent=args.agent))
        print(result.model_dump_json(indent=2))
    elif args.command == "work" and args.work_command == "record":
        result = runtime.record_work_event(
            WorkEventRequest(
                session_id=args.session_id,
                kind=WorkEventKind(args.kind),
                content=args.content,
                files=args.file,
                symbols=args.symbol,
                commands=args.commands,
                tests=args.test,
            )
        )
        print(result.model_dump_json(indent=2))
    elif args.command == "work" and args.work_command == "prepare":
        result = runtime.prepare_work(
            WorkPrepareRequest(
                goal=args.goal,
                scope=args.scope,
                files=args.file,
                symbols=args.symbol,
                budget_tokens=args.budget,
                intent=MemoryIntent(args.intent) if args.intent else None,
            )
        )
        print(result.model_dump_json(indent=2))
    elif args.command == "work" and args.work_command == "finish":
        result = runtime.finish_work(
            WorkFinishRequest(
                session_id=args.session_id,
                outcome=args.outcome,
                success=not args.failed,
                remaining_risk=args.risk,
                files=args.file,
                tests=args.test,
            )
        )
        print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
