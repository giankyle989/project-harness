"""One finite worker per run. Child startup and progress survive CLI disconnects."""
from contextlib import nullcontext
import json
import os
import secrets
import subprocess
import sys
import time

from . import budget, scheduler
from .scheduler import _owner
from .state import StateError, _event

_TICKET = 'PROJECT_HARNESS_WORKER_TICKET'


def reconcile(state, run, job, attempt, evidence, *, confirm_exit=False):
    """Only a human can confirm that an uncertain adapter and its descendants exited."""
    if (confirm_exit is not True or type(attempt) is not int or not isinstance(evidence, str)
            or not evidence.strip() or len(evidence.encode()) > 1024):
        raise StateError("reconcile requires --confirm-exit, --attempt and --evidence of exit")
    with _owner(state, run):
        rows = state.get(run)["jobs"]
        row = next((j for j in rows if j["id"] == job), None)
        if not row or row["attempts"] != attempt or row["status"] != "uncertain":
            raise StateError("expected matching uncertain job and attempt")
        state.reconcile(run, job, row["token"], "pending",
                        {"attempt": attempt, "confirmed_exit": evidence.strip()})


def _retry(state, run, result):
    if result.get("reason"):
        return False
    record = state.get(run)
    failed = [j for j in record["jobs"] if j["status"] == "failed"]
    if (record["status"] != "active" or not failed or
            any(j["status"] in ("blocked", "uncertain", "claimed") for j in record["jobs"]) or
            any(j["attempts"] != 1 or j["spec"]["kind"] not in ("check", "context")
                or not isinstance(j["result"], dict) or j["result"].get("retryable") is not True
                or budget.denied(result["budget"], j["spec"], False) for j in failed)):
        return False
    for job in failed:
        state.reconcile(run, job["id"], job["token"], "pending",
                        {"retry": job["result"]["error"], "attempt": 1})
    return True


def _drive(state, run, options):
    waits = 0
    while True:
        # On a progressing batch avoid a second full source scan and hardware
        # probe just to render a status that would be immediately discarded.
        if scheduler._step(state, run, guard=nullcontext(True), require_idle=True, **options):
            waits = 0
            continue
        result = scheduler.summary(state, run, **options)
        status = result["status"]
        if status == "succeeded":
            from .publish import publish
            result["bundle"] = publish(state, run)
            return result
        if status == "failed" and _retry(state, run, result):
            time.sleep(0.25)
            continue
        if status == "active":
            if any(j["status"] == "claimed" for j in result["jobs"]):
                result["reason"] = "outstanding claim, await completion or lease expiry"
                return result
        elif status != "throttled" and result.get("reason") != "named resource held":
            return result
        if waits == 3:
            return result
        delay = 0.25 * 2**waits
        state.record(run, "worker_wait", {"seconds": delay, "reason": result.get("reason", "no progress")})
        time.sleep(delay)
        waits += 1


def _validate(state, run, allow_agent, concurrency):
    budget.bound(concurrency, "concurrency")
    caps = budget.limits(state.get(run)["objective"])
    if type(allow_agent) is not bool or (allow_agent and not caps["max_agent_calls"]):
        raise StateError("--allow-agent requires a positive max_agent_calls")


def work(state, run, *, allow_agent=False, concurrency=1):
    _validate(state, run, allow_agent, concurrency)
    options = dict(allow_agent=allow_agent, concurrency=concurrency)
    with _owner(state, run):
        pid = os.getpid()
        ticket = os.environ.pop(_TICKET, None)
        with state.transaction() as db:
            now = state.clock()
            if ticket is not None:
                # Any intervening change (including pause or cancellation) voids this launch.
                row = db.execute("SELECT kind,data,at FROM events WHERE run=? ORDER BY seq DESC LIMIT 1",
                                 (run,)).fetchone()
                if (row["kind"] != "worker_requested" or json.loads(row["data"]) != {"ticket": ticket, **options}
                        or now - row["at"] > 10):
                    raise StateError("expired or cancelled worker launch")
            _event(db, run, None, "worker_started", now, {"pid": pid, "ticket": ticket, **options})
        status = "interrupted"
        try:
            result = _drive(state, run, options)
            status = result["status"]
            return result
        finally:
            state.record(run, "worker_stopped", {"pid": pid, "status": status})


def detach(state, run, *, allow_agent=False, concurrency=1):
    """Acknowledge only a newly acquired lock. Never retry an uncertain launch."""
    _validate(state, run, allow_agent, concurrency)
    with _owner(state, run):
        if state.get(run)["status"] != "active":
            raise StateError("requires an active run")
        ticket = secrets.token_hex(16)
        state.record(run, "worker_requested", {"ticket": ticket, "allow_agent": allow_agent,
                                                "concurrency": concurrency})
    args = [sys.executable, "-B", str(state.root / ".harness/harness.py"), "autonomy",
            "worker", run, "--concurrency", str(concurrency)]
    if allow_agent:
        args.append("--allow-agent")
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        options = dict(creationflags=flags, startupinfo=startup)
    else:
        options = dict(start_new_session=True)
    try:
        child = subprocess.Popen(args, cwd=state.root, shell=False, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 env={**os.environ, _TICKET: ticket}, **options)
    except OSError:
        state.record(run, "worker_cancelled", {"ticket": ticket})
        raise
    deadline = time.monotonic() + 10
    while True:
        done = child.poll() is not None or time.monotonic() >= deadline
        # Serialize cancellation with the child's acknowledgement. A late child
        # cannot consume a revoked ticket, even if its PID has been reused.
        with state.transaction() as db:
            row = db.execute("""SELECT kind,data FROM events WHERE run=? AND
                                kind IN ('worker_started','worker_requested','worker_cancelled')
                                ORDER BY seq DESC LIMIT 1""", (run,)).fetchone()
            data = json.loads(row["data"])
            if data.get("ticket") != ticket:
                break
            if row["kind"] == "worker_started" and data["pid"] == child.pid:
                return {"id": run, "status": "launched", "pid": child.pid}
            if done:
                _event(db, run, None, "worker_cancelled", state.clock(), {"ticket": ticket})
                break
        time.sleep(0.1)
    raise StateError(f"worker {child.pid} startup unconfirmed, inspect status and events before retry")
