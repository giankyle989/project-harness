"""Private, read-only project comparisons and explicit increments of actual usage."""
from contextlib import closing
import json
import sqlite3

from harness import ROOT, inside, key, require, task_record


def _validate(row):
    require(isinstance(row, dict) and isinstance(row.get("task"), str), "Invalid usage record")
    key(row["task"])
    for name in ("seconds", "usd", "tokens", "context_bytes"):
        n = row.get(name)
        if name != "seconds" and n is None:
            continue
        types = (int, float) if name in ("seconds", "usd") else (int,)
        require(type(n) in types and 0 <= n <= 10**15 and (name != "seconds" or n > 0),
                f"Invalid {name} measurement")
    require(type(row.get("rework", False)) is bool, "Invalid rework flag")


def record(args):
    task_record(args.task)
    row = {k: getattr(args, k) for k in ("task", "seconds", "tokens", "context_bytes", "usd", "rework")}
    _validate(row)
    path = inside(".harness/local/usage.jsonl")
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        print(json.dumps(row, allow_nan=False), file=stream)
    print("Recorded measured time locally.")


def manual(root):
    path = inside(".harness/local/usage.jsonl", root)
    tasks = {}
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                _validate(row)
                totals = tasks.setdefault(row["task"], dict(seconds=0, tokens=0, context_bytes=0,
                                                             usd=0, rework_seconds=0))
                for field in ("seconds", "tokens", "context_bytes", "usd"):
                    previous, value = totals[field], row.get(field)
                    totals[field] = None if previous is None or value is None else previous + value
                if row.get("rework"):
                    totals["rework_seconds"] += row["seconds"]
    return tasks


def automatic(root):
    path = inside(".harness/local/autonomy/state.sqlite3", root)
    if not path.exists():
        return None
    for suffix in ("-journal", "-shm", "-wal"):
        inside(".harness/local/autonomy/state.sqlite3" + suffix, root)
    from autonomy import meter

    # Never run a second project's Python or open its database for writing.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        attempts, retries, failed, uncertain = db.execute("""
            SELECT total(attempts),total(max(0,attempts-1)),count(*) FILTER(WHERE status='failed'),
                   count(*) FILTER(WHERE status='uncertain') FROM jobs""").fetchone()
        calls = db.execute("""SELECT count(*) FROM events
                              WHERE kind='budget_reserved' AND json_extract(data,'$.agent_calls')=1""").fetchone()[0]
        runs, seconds = db.execute("""SELECT count(*),total(last-first) FROM (
            SELECT run,min(at) FILTER(WHERE kind='claimed') AS first,
                   max(at) FILTER(WHERE kind IN ('succeeded','failed','cancelled','blocked','uncertain')) AS last
            FROM events GROUP BY run HAVING last>=first AND
                count(*) FILTER(WHERE kind='claimed') =
                count(*) FILTER(WHERE kind IN ('succeeded','failed','cancelled','blocked','uncertain')))""").fetchone()
        readings = db.execute("SELECT data FROM events WHERE kind='measurement' ORDER BY seq")
        return dict(timed_runs=runs, elapsed_seconds=round(seconds, 6), attempts=int(attempts),
                    retries=int(retries), failed_jobs=failed, uncertain_jobs=uncertain,
                    reserved_agent_calls=calls, **meter.summarize(calls, (json.loads(r[0]) for r in readings)))


def _display(value):
    return "unknown" if value is None else f"{value:g}"


def run(args):
    if args.action == "usage":
        return record(args)
    roots = [ROOT, *(p.resolve(strict=True) for p in args.project)]
    require(len(roots) == len(set(roots)) and len(roots) <= 32, "Choose up to 32 distinct projects")
    projects = []
    for root in roots:
        require(inside(".harness", root).is_dir(), "Expected an installed project")
        try:
            projects.append(dict(project=str(root), tasks=manual(root), worker=automatic(root)))
        except sqlite3.Error as exc:
            raise ValueError(f"Cannot read local worker measurements for {root}") from exc
    if args.json:
        print(json.dumps(projects, allow_nan=False))
        return
    for project in projects:
        print(project["project"])
        print("Task | Measured seconds | Rework seconds | Tokens | Context bytes | Actual USD")
        for task, totals in sorted(project["tasks"].items()):
            print(task, *(_display(totals[k]) for k in ("seconds", "rework_seconds", "tokens",
                                                       "context_bytes", "usd")), sep=" | ")
        worker = project["worker"]
        if worker:
            print("Worker | " + " | ".join(f"{k}={_display(v)}" for k, v in worker.items()
                                         if k not in ("replies_by_model", "usd")))
