"""Read local receipts and compare fixed outcomes. Never launch or reconcile work."""
from collections import Counter, defaultdict
import json
import math

from . import budget, evaluation, meter, scheduler
from .state import StateError

_ACTIONS = {
    "invalid output": "Check UTF-8 and nonempty output within 64 KiB on a local fixture before another call.",
    "required text missing": ("Check task identity, truncation and producer errors before correcting the cause of "
                               "missing text. Keep acceptance rules unchanged and rerun passing and failing fixtures."),
    "forbidden text present": ("Check task identity, truncation and producer errors before correcting the cause of "
                                "forbidden text. Keep acceptance rules unchanged and rerun passing and failing fixtures."),
    "adapter failure": "Reproduce the failing adapter with a minimal local input before spending a retry.",
    "cancelled": "Review the remaining attempt and call budget before resuming cancelled work.",
    "blocked": "Freeze source inputs for the run and submit a fresh ID after review.",
    "uncertain": "Check for surviving descendants and confirm exit before manual reconciliation.",
}


def _read(state, run):
    # One consistent view without State.get's side effect of expiring other runs.
    with state.transaction() as db:
        row = db.execute("SELECT objective,status FROM runs WHERE id=?", (run,)).fetchone()
        if not row:
            raise StateError("unknown run")
        jobs = [dict(j, spec=json.loads(j["spec"]), result=json.loads(j["result"]))
                for j in db.execute("SELECT * FROM jobs WHERE run=? ORDER BY rowid", (run,))]
        events = [dict(e, data=json.loads(e["data"])) for e in db.execute(
            """SELECT * FROM events WHERE run=? AND kind IN
               ('created','claimed','succeeded','failed','blocked','uncertain','cancelled','measurement') ORDER BY seq""", (run,))]
        first = events[0]["seq"] if events else 0
        earlier = db.execute("""SELECT run,kind,data FROM events WHERE seq>=? AND seq<? AND run<>?
                             AND kind IN ('failed','blocked','uncertain','cancelled') ORDER BY seq DESC LIMIT 256""",
                             (first - 4096, first, run)).fetchall()
    spec = json.loads(row["objective"])
    scheduler._validate(spec)
    if (spec.get("id") != run or [j["spec"] for j in jobs] != spec["jobs"]
            or any(j["id"] != j["spec"]["id"] for j in jobs)):
        raise StateError("run inputs changed")
    receipts = {e["job"]: e["data"] for e in events if e["kind"] in ("created", "succeeded")}
    return dict(objective=spec, jobs=jobs, receipts=receipts, status=row["status"]), events, earlier


def _category(kind, data):
    if kind != "failed":
        return kind
    reason = data.get("reason")
    if reason in ("invalid output", "required text missing", "forbidden text present"):
        return reason
    return "adapter failure"


def _measure(jobs, events, earlier, ledger):
    prior, counts, retries, seconds = Counter(), Counter(), Counter(), Counter()
    runs = defaultdict(set)
    for run, kind, data in earlier:
        key = _category(kind, json.loads(data))
        prior[key] += 1
        runs[key].add(run)

    durations = {j["id"]: [] for j in jobs}
    claims, last_error = {}, {}
    totals = Counter()
    start = end = previous = None
    valid = True
    for event in events:
        kind, job, at, data = (event[k] for k in ("kind", "job", "at", "data"))
        if kind in ("created", "measurement"):
            continue
        if job not in durations or not isinstance(data, dict) or not data.get("token"):
            raise StateError("invalid attempt event")
        valid &= previous is None or at >= previous
        previous = at
        totals[kind] += 1
        if kind == "claimed":
            if start is None:
                start = at
            valid &= job not in claims
            claims[job] = (at, data["token"])
            if job in last_error:
                retries[last_error.pop(job)] += 1
            continue
        end = at
        since, token = claims.pop(job, (at, None))
        valid &= token == data["token"] and at >= since and math.isfinite(at - since)
        durations[job].append(at - since)
        if kind != "succeeded":
            category = _category(kind, data)
            last_error[job] = category
            counts[category] += 1
            seconds[category] += at - since

    valid &= all(len(durations[j["id"]]) == j["attempts"] for j in jobs)
    valid &= not claims and totals["claimed"] == ledger["attempts"]
    elapsed = None
    if valid and start is not None and end is not None and end >= start and math.isfinite(end - start):
        elapsed = round(end - start, 6)
    measured = dict(elapsed_seconds=elapsed, attempts=ledger["attempts"], retries=sum(retries.values()),
                    failed=totals["failed"], blocked=totals["blocked"], uncertain=totals["uncertain"],
                    cancelled=totals["cancelled"],
                    reserved_agent_calls=ledger["agent_calls"],
                    reserved_seconds=ledger["reserved_seconds"],
                    **meter.summarize(ledger["agent_calls"], (e["data"] for e in events
                                                            if e["kind"] == "measurement")))
    ranked = sorted(counts.keys() | prior.keys(), key=lambda k: (-counts[k], -prior[k], -seconds[k], k))
    suggestions = [dict(category=k, count=counts[k], retries=retries[k], prior_count=prior[k],
                        prior_runs=len(runs[k]), incident_seconds=round(seconds[k], 6) if valid else None,
                        action=_ACTIONS[k]) for k in ranked]
    return measured, suggestions, durations


def _replay(jobs, durations, width):
    """Repeat the scheduler's ordered batches with fixed claim-to-outcome times."""
    done, attempts = set(), Counter()
    elapsed = 0
    batches = 0
    while len(done) < len(jobs):
        busy, batch = set(), []
        for job in jobs:
            key = job["id"]
            names = set(map(str.casefold, job.get("resources", [])))
            if key in done or not done.issuperset(job.get("deps", [])) or busy & names:
                continue
            busy.update(names)
            batch.append(key)
            if len(batch) == width:
                break
        if not batch:
            raise StateError("invalid replay graph")
        elapsed += max(durations[key][attempts[key]] for key in batch)
        batches += 1
        for key in batch:
            attempts[key] += 1
            if attempts[key] == len(durations[key]):
                done.add(key)
    return dict(width=width, batches=batches, seconds=round(elapsed, 6))


def analyze(state, run):
    record, events, earlier = _read(state, run)
    spec, jobs = record["objective"], record["jobs"]
    caps = budget.limits(spec)
    ledger = budget.usage(caps, jobs)
    measured, suggestions, durations = _measure(jobs, events, earlier, ledger)
    _, verified, stale = evaluation.verify(state.root, record)
    status = record["status"]
    if status == "active":
        statuses = {j["status"] for j in jobs}
        status = next((s for s in ("uncertain", "failed", "blocked") if s in statuses),
                      "succeeded" if len(verified) == len(jobs) else "active")
    result = dict(id=run, status=status, measured=measured, recommendations=suggestions, projections=[],
                  history="Up to 256 incidents in the 4096 events before creation, across local runs.")
    if stale:
        result.update(status="blocked", reason="stale evidence or inputs")
    elif status != "succeeded" or len(verified) != len(jobs):
        result["reason"] = "comparison requires a fully verified successful run"
    elif measured["elapsed_seconds"] is None or measured["uncertain"] or not all(durations.values()):
        result["reason"] = "missing or uncertain attempt timing"
    elif (ledger["attempts"] > caps["max_attempts"] or ledger["agent_calls"] > caps["max_agent_calls"]
          or ledger["reserved_seconds"] > caps["max_seconds"]
          or ledger["reserved_context_bytes"] > caps["max_context_bytes"]
          or ledger["reserved_output_tokens"] > caps["max_output_tokens"]):
        result["reason"] = "attempts exceed approved limits"
    else:
        result["assumptions"] = ("Simulation uses observed claim durations, retries and named locks. "
                                 "Excludes inter-batch waits, other runs and changing host pressure.")
        result["projections"] = [_replay(spec["jobs"], durations, width)
                                 for width in range(1, caps["concurrency"] + 1)]
    return result
