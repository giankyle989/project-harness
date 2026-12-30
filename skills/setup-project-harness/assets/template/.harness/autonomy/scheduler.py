"""One bounded batch from a validated, immutable local objective."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import errno
import json
import os
import re
import stat

from . import budget, evaluation, meter, resources, runtime
from .state import StateError, _event, _expire, _job, _link, _run

MAX_BYTES = 256 * 1024


@contextmanager
def _owner(state, run, *, skip_busy=False):
    # The kernel releases the lock on process death. Never unlink a lock file
    # while another process may have an open descriptor for the same run.
    state.get(run)
    key = sha256(run.encode()).hexdigest()
    path = state.root / ".harness/local/autonomy" / f"worker-{key}.lock"
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _link(info):
            raise StateError("unsafe worker lock")
    with path.open("a+b") as lock:
        info = os.fstat(lock.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                path.is_symlink() or _link(path.lstat())):
            raise StateError("unsafe worker lock")
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if skip_busy and exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                yield False
                return
            raise StateError("worker already running or lock unavailable") from exc
        yield True


def _validate(spec):
    if not isinstance(spec, dict) or spec.keys() - {"id", "goal", "jobs", "limits", "rates"}:
        raise StateError("expected only id, goal, jobs and optional limits or rates")
    if not isinstance(spec.get("goal"), str) or not spec["goal"].strip():
        raise StateError("missing goal")
    if not isinstance(spec.get("jobs"), list) or not 1 <= len(spec["jobs"]) <= 128:
        raise StateError("expected 1 to 128 jobs")
    budget.limits(spec)
    for job in spec["jobs"]:
        if not isinstance(job, dict):
            raise StateError("invalid job")
        resources = job.get("resources", [])
        if (not isinstance(resources, list) or len(resources) > 16 or
                any(not isinstance(r, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", r)
                    for r in resources) or len(set(map(str.casefold, resources))) != len(resources)):
            raise StateError("invalid resources")
        for key in ("requires", "forbids"):
            values = job.get(key, [])
            if (not isinstance(values, list) or len(values) > 32 or
                    any(not isinstance(v, str) or not v.strip() or len(v) > 1024 for v in values)):
                raise StateError(f"invalid {key}")
        runtime.validate_job(job)
    meter.validate_rates(spec)
    if len(json.dumps(spec, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()) > MAX_BYTES:
        raise StateError("objective exceeds 256 KiB")


def submit(state, spec):
    _validate(spec)
    # State.create also checks identifiers, graph integrity and identical replay.
    state.create(spec.get("id"), spec, spec["jobs"], approval=evaluation.approval(state.root, spec))
    return spec["id"]


def _snapshot(state, run):
    record = state.get(run, proof=True)
    spec = record["objective"]
    _validate(spec)
    jobs = record["jobs"]
    if (spec.get("id") != run or [j["spec"] for j in jobs] != spec["jobs"] or
            any(j["spec"]["id"] != j["id"] for j in jobs)):
        raise StateError("run inputs changed")
    record["approval"], record["verified"], record["stale"] = evaluation.verify(state.root, record)
    if record["status"] != "active":
        return record, []
    statuses = {j["status"] for j in jobs}
    if record["stale"]:
        statuses.add("blocked")
    for status in ("uncertain", "failed", "blocked"):
        if status in statuses:
            record["status"] = status
            return record, []
    done = {j["id"] for j in jobs if j["status"] == "succeeded"}
    if len(done) == len(jobs):
        record["status"] = "succeeded"
        return record, []
    ready = [j["spec"] for j in jobs if j["status"] == "pending"
             and done.issuperset(j["spec"].get("deps", []))]
    if not ready and "claimed" not in statuses:
        record["status"] = "blocked"
    return record, ready


def summary(state, run, *, allow_agent=False, concurrency=1):
    record, ready = _snapshot(state, run)
    jobs = record["jobs"]
    status = record["status"]
    caps = budget.limits(record["objective"])
    ledger = budget.usage(caps, jobs)
    reason = "stale evidence or inputs, review and use a new run id" if record["stale"] else ""
    if ready and not any(j["status"] == "claimed" for j in jobs):
        available = [j for j in ready if not budget.denied(ledger, j, allow_agent)]
        if not available:
            status, reason = "blocked", budget.denied(ledger, ready[0], allow_agent)
        else:
            with state.transaction() as db:
                claims = db.execute("SELECT spec FROM jobs WHERE run<>? AND status IN ('claimed', 'uncertain')",
                                    (run,)).fetchall()
            held = {r.casefold() for row in claims for r in json.loads(row[0]).get("resources", [])}
            if all(held.intersection(map(str.casefold, j.get("resources", []))) for j in available):
                status, reason = "blocked", "named resource held"
            else:
                width, pressure = resources.capacity(state.root, min(concurrency, caps["concurrency"]), caps)
                if width <= len(claims):
                    status, reason = "throttled", pressure or "concurrency limit"
    return {"id": run, "status": status, "budget": ledger,
            **({"reason": reason} if reason else {}),
            "jobs": [{"id": j["id"], "kind": j["spec"]["kind"], "status": j["status"],
                      "attempts": j["attempts"]} for j in jobs]}


def _can_dispatch(state, run, job, token, attempt):
    # A batch may wait between reservation and its adapter thread starting.
    with state.transaction() as db:
        now = state.clock()
        _expire(db, now)
        row = _job(db, run, job)
        if (row["status"] != "claimed" or row["token"] != token or row["attempts"] != attempt
                or row["expires"] is None or row["expires"] <= now):
            return False
        status = _run(db, run)["status"]
        if status == "active":
            return True
        # No adapter started. Release the resource, keeping the charged attempt.
        db.execute("""UPDATE jobs SET status='pending', token=NULL, expires=NULL
                      WHERE run=? AND id=?""", (run, job))
        _event(db, run, job, "cancelled", now,
               {"token": token, "attempt": attempt, "reason": f"run {status} before dispatch"})
        return False


def _dispatch(state, record, spec, token, attempt, results, timeout, allow_agent):
    run = record["id"]
    job = spec["id"]
    if not _can_dispatch(state, run, job, token, attempt):
        return None
    measurement = None
    try:
        inputs = {key: results[key]["text"] for key in spec.get("deps", [])}
        text = runtime.execute(state.root, spec, inputs, timeout=timeout,
                               allow_agent=allow_agent and spec["kind"] == "draft")
        measurement = meter.observe(record["objective"], spec, text)
        result = evaluation.evaluate(record["approval"], spec, token, attempt, record["verified"], text)
        result["_usage"] = measurement
        return result
    except evaluation.Rejected as exc:
        state.finish(run, job, token, "failed", {"error": str(exc)}, usage=measurement)
    except TimeoutError:
        state.hold(run, job, token)
    except (KeyError, TypeError, ValueError, RuntimeError, OSError) as exc:
        # Adapter diagnostics may contain private output. Retain only a safe category or exit code.
        code = re.match(r"(?:adapter|draft) exited -?[0-9]+", str(exc))
        invalid = str(exc) == "invalid or empty adapter output"
        retryable = (spec["kind"] in ("check", "context") and not invalid
                     and isinstance(exc, (RuntimeError, OSError)))
        reason = "invalid output" if invalid else code[0] if code else type(exc).__name__
        state.finish(run, job, token, "failed", {"error": reason, "retryable": retryable})


def _complete(state, run, batch, workers):
    results = [worker.result() for worker in workers]
    if not any(results):
        return
    # One fresh snapshot for the entire batch, including any changes during execution.
    latest, _ = _snapshot(state, run)
    for (spec, token), result in zip(batch, results):
        if result is None:
            continue
        job = spec["id"]
        manifest = result["manifest"]
        measurement = result.pop("_usage")
        if job in latest["stale"] or any(latest["verified"].get(k) != v for k, v in manifest["deps"].items()):
            state.finish(run, job, token, "blocked", {"error": "inputs changed during execution"},
                         usage=measurement)
        else:
            state.finish(run, job, token, "succeeded", result, evaluation=evaluation.digest(manifest),
                         usage=measurement)


def step(state, run, *, allow_agent=False, concurrency=1):
    return _step(state, run, allow_agent=allow_agent, concurrency=concurrency,
                 guard=_owner(state, run, skip_busy=True))


def _step(state, run, *, allow_agent, concurrency, guard, require_idle=False):
    budget.bound(concurrency, "concurrency")
    record, ready = _snapshot(state, run)
    caps = budget.limits(record["objective"])
    if type(allow_agent) is not bool or (allow_agent and not caps["max_agent_calls"]):
        raise StateError("--allow-agent requires a positive max_agent_calls")
    if not ready or (require_idle and any(j["status"] == "claimed" for j in record["jobs"])):
        return 0
    ledger = budget.usage(caps, record["jobs"])
    if all(budget.denied(ledger, j, allow_agent) for j in ready):
        if not require_idle:
            state.record(run, "budget_blocked", {"reason": budget.denied(ledger, ready[0], allow_agent)})
        return 0
    requested = min(concurrency, caps["concurrency"])
    width, reason = resources.capacity(state.root, requested, caps)
    if width < requested:
        state.record(run, "throttled", {"reason": reason or "resource capacity", "slots": width})
        if width == 0:
            return 0
    # Workers already own the run. Standalone callers acquire the same lock
    # before claiming and keep it through completion to exclude reconciliation.
    with guard as acquired:
        if not acquired:
            return 0
        return _batch(state, run, record, ready, width, caps["timeout"], allow_agent)


def _batch(state, run, record, ready, width, timeout, allow_agent):
    results = {j["id"]: j["result"] for j in record["jobs"]}
    attempts = {j["id"]: j["attempts"] + 1 for j in record["jobs"]}
    # Claim in submission order before any worker can finish and free a resource.
    batch = []
    for spec in ready:
        token = state.claim(run, spec["id"], ttl=timeout + 30, width=width, allow_agent=allow_agent,
                            expected={"objective": record["objective"], "attempts": attempts[spec["id"]] - 1})
        if token:
            batch.append((spec, token))
        if len(batch) == width:
            break
    if batch:
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            workers = [pool.submit(_dispatch, state, record, spec, token, attempts[spec["id"]],
                                   results, timeout, allow_agent)
                       for spec, token in batch]
            _complete(state, run, batch, workers)
    return len(batch)
