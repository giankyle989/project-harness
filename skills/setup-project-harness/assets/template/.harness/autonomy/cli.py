"""Explicit local controls. Keep prompts, results and lease tokens out of stdout."""
import json
from pathlib import Path

from . import scheduler
from .state import State


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _invalid(value):
    raise ValueError("invalid JSON number")


def _read(path):
    with Path(path).open("rb") as source:
        data = source.read(scheduler.MAX_BYTES + 1)
    if len(data) > scheduler.MAX_BYTES:
        raise ValueError("objective exceeds 256 KiB")
    try:
        return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=_invalid)
    except RecursionError as exc:
        raise ValueError("objective nested too deeply") from exc


def run(root, args):
    op = args.operation
    if (args.allow_agent or args.concurrency is not None) and op not in ("step", "worker"):
        raise ValueError("--allow-agent and --concurrency require step or worker")
    if args.detach and op != "worker":
        raise ValueError("--detach requires worker")
    if op != "reconcile" and (args.confirm_exit or any(
            x is not None for x in (args.job, args.attempt, args.evidence))):
        raise ValueError("exit confirmation options require reconcile")
    if (args.digest is not None) != (op == "build-verify"):
        raise ValueError("--digest required exclusively for build-verify")
    if op in ("build-manifest", "build-verify"):
        from .builds import manifest

        print(json.dumps(manifest(root, args.target, args.build, digest=args.digest)))
        return
    if args.build is not None:
        raise ValueError("--build requires build-manifest or build-verify")
    run_id = args.target
    state = State(root)
    if op == "start":
        run_id = scheduler.submit(state, _read(args.target))
    elif op == "events":
        events = []
        for event in state.events(run_id):
            item = {k: event[k] for k in ("seq", "run", "job", "kind", "at")}
            if event["kind"] in ("worker_started", "worker_stopped"):
                item["pid"] = event["data"]["pid"]
            if event["kind"] == "worker_stopped":
                item["status"] = event["data"]["status"]
            events.append(item)
        print(json.dumps(events))
        return
    elif op == "analyze":
        from .learning import analyze

        report = analyze(state, run_id)
        print(json.dumps(report, allow_nan=False))
        if not report["projections"]:
            raise SystemExit(1)
        return
    elif op == "bundle":
        from .publish import publish

        print(json.dumps(publish(state, run_id)))
        return
    elif op == "worker":
        from .worker import detach, work

        launch = detach if args.detach else work
        result = launch(state, run_id, allow_agent=args.allow_agent, concurrency=args.concurrency or 1)
        print(json.dumps(result))
        if result["status"] not in ("succeeded", "launched"):
            raise SystemExit(1)
        return
    elif op == "reconcile":
        from .worker import reconcile

        reconcile(state, run_id, args.job, args.attempt, args.evidence, confirm_exit=args.confirm_exit)
    elif op == "step":
        attempted = scheduler.step(state, run_id, allow_agent=args.allow_agent, concurrency=args.concurrency or 1)
    elif op != "status":
        state.control(run_id, {"pause": "paused", "resume": "active", "stop": "stopped"}[op])
    result = scheduler.summary(state, run_id, allow_agent=args.allow_agent, concurrency=args.concurrency or 1)
    if op == "step":
        result["attempted"] = attempted
    print(json.dumps(result))
    if op == "step" and result["status"] not in ("active", "succeeded"):
        raise SystemExit(1)
