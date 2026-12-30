"""Reserve whole adapter invocations and full timeouts, including unknown outcomes."""
import json

from . import resources
from .state import StateError, _event

MAX_CONCURRENCY = 8
# Reserve the full requested ceiling for every attempt, including uncertain ones.
_DRAFT = {"context_bytes": 65536, "output_tokens": 1024}
_DEFAULTS = {"concurrency": MAX_CONCURRENCY, "timeout": 60, "max_attempts": 128,
             "max_agent_calls": 0, "max_seconds": 307200,
             **{"max_" + field: 128 * size for field, size in _DRAFT.items()}}
_CAPS = dict(_DEFAULTS, timeout=300, max_attempts=1024, max_agent_calls=128)


def bound(value, name):
    minimum = 0 if name == "max_agent_calls" else 1
    if type(value) is not int or not minimum <= value <= _CAPS[name]:
        raise StateError(f"{name} must be an integer from {minimum} to {_CAPS[name]}")
    return value


def limits(objective):
    supplied = objective.get("limits", {})
    if not isinstance(supplied, dict) or supplied.keys() - _DEFAULTS.keys() - resources.LIMIT_KEYS:
        raise StateError("invalid limits")
    for key in supplied.keys() & _DEFAULTS.keys():
        bound(supplied[key], key)
    resources.validate(supplied)
    return {**_DEFAULTS, **supplied}


def usage(caps, jobs):
    attempts = sum(j["attempts"] for j in jobs)
    drafts = [j for j in jobs if j["spec"]["kind"] == "draft"]
    calls = sum(j["attempts"] for j in drafts)
    reserved = {"reserved_" + field: sum(j["attempts"] * j["spec"].get("max_" + field, size)
                                         for j in drafts) for field, size in _DRAFT.items()}
    return dict(caps, attempts=attempts, agent_calls=calls, reserved_seconds=attempts * caps["timeout"],
                **reserved)


def denied(ledger, spec, allow_agent):
    if ledger["attempts"] >= ledger["max_attempts"]:
        return "max_attempts exhausted"
    if ledger["reserved_seconds"] + ledger["timeout"] > ledger["max_seconds"]:
        return "max_seconds insufficient for next timeout"
    if spec["kind"] == "draft":
        if ledger["agent_calls"] >= ledger["max_agent_calls"]:
            return "max_agent_calls exhausted or disabled"
        for field, size in _DRAFT.items():
            limit = "max_" + field
            if ledger["reserved_" + field] + spec.get(limit, size) > ledger[limit]:
                return limit + " insufficient for next draft"
        if allow_agent is not True:
            return "agent requires --allow-agent for this invocation"
    return ""


def reserve(db, run, job, now, objective, spec, width, allow_agent):
    """Under BEGIN IMMEDIATE. Attempts increment in the same transaction as this event."""
    caps = limits(objective)
    rows = db.execute("SELECT spec,attempts,status FROM jobs WHERE run=? ORDER BY rowid", (run,)).fetchall()
    if any(row["status"] in ("uncertain", "failed", "blocked") for row in rows):
        return False
    jobs = [dict(row, spec=json.loads(row["spec"])) for row in rows]
    if [j["spec"] for j in jobs] != objective["jobs"]:
        raise StateError("run inputs changed")
    ledger = usage(caps, jobs)
    claims = db.execute("SELECT count(*) FROM events WHERE run=? AND kind='claimed'", (run,)).fetchone()[0]
    if ledger["attempts"] != claims:
        raise StateError("inconsistent attempt count")
    reason = denied(ledger, spec, allow_agent)
    if reason:
        _event(db, run, job, "budget_blocked", now, {"reason": reason})
        return False
    active = db.execute("SELECT count(*) FROM jobs WHERE status IN ('claimed','uncertain')").fetchone()[0]
    if active >= min(bound(width, "concurrency"), caps["concurrency"]):
        _event(db, run, job, "throttled", now, {"reason": "concurrency limit", "active": active})
        return False
    _event(db, run, job, "budget_reserved", now,
           {"attempts": 1, "agent_calls": int(spec["kind"] == "draft"), "reserved_seconds": caps["timeout"]})
    return True
