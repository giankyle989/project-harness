"""Durable local runs. Serialize claim, checkpoint and recovery with their events."""
import json
import re
import secrets
import sqlite3
import stat
import time
from contextlib import closing, contextmanager
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from sys import float_info


class StateError(ValueError):
    """Invalid input, unsafe storage or rejected transition."""


def _encode(value):
    try:
        return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise StateError(f"invalid JSON: {exc}") from exc


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value):
        raise StateError(f"invalid identifier: {value!r}")
    return value


def _validate(run, objective, jobs):
    _name(run)
    if not isinstance(objective, dict) or not objective or not isinstance(jobs, list) or not jobs:
        raise StateError("expected objective and nonempty job list")
    graph = {}
    for spec in jobs:
        if not isinstance(spec, dict):
            raise StateError("invalid job")
        job = _name(spec.get("id"))
        if job in graph:
            raise StateError("duplicate job")
        for key in ("deps", "resources"):
            items = spec.get(key, [])
            if not isinstance(items, list) or any(
                not isinstance(i, str) or not i or i.strip() != i for i in items
            ) or len(set(items)) != len(items):
                raise StateError(f"invalid {key}")
        graph[job] = spec.get("deps", [])
    if any(dep not in graph for deps in graph.values() for dep in deps):
        raise StateError("unknown dependency")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise StateError("dependency cycle") from exc


def _link(info):
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _storage(root):
    # Check every open, including SQLite's temporary siblings and dangling links.
    directory = root / ".harness/local/autonomy"
    for folder in (root, root / ".harness", root / ".harness/local", directory):
        if folder != root:
            folder.mkdir(exist_ok=True)
        if folder.resolve(strict=True) != folder or _link(folder.lstat()):
            raise StateError(f"unsafe storage: {folder}")
    path = directory / "state.sqlite3"
    for suffix in ("", "-journal", "-wal", "-shm"):
        file = path.with_name(path.name + suffix)
        try:
            info = file.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _link(info):
            raise StateError(f"unsafe storage: {file}")
    return path


def _event(db, run, job, kind, at, data=None):
    db.execute("INSERT INTO events(run,job,kind,at,data) VALUES (?,?,?,?,?)",
               (run, job, kind, at, _encode(data)))


def _run(db, run):
    row = db.execute("SELECT * FROM runs WHERE id=?", (run,)).fetchone()
    if not row:
        raise StateError("unknown run")
    return row


def _job(db, run, job):
    row = db.execute("SELECT * FROM jobs WHERE run=? AND id=?", (run, job)).fetchone()
    if not row:
        raise StateError("unknown job")
    return row


def _expire(db, now):
    rows = db.execute("SELECT run,id,token,attempts FROM jobs WHERE status='claimed' AND expires<=?", (now,)).fetchall()
    for run, job, token, attempt in rows:
        db.execute("UPDATE jobs SET status='uncertain' WHERE run=? AND id=?", (run, job))
        _event(db, run, job, "uncertain", now,
               {"token": token, "attempt": attempt, "reason": "lease expired"})
    return len(rows)


def _time(value, field="time"):
    if type(value) not in (float, int) or not -float_info.max <= value <= float_info.max:
        raise StateError(f"invalid {field}")
    return float(value)


def _deadline(now, ttl):
    deadline = now + _time(ttl, "lease duration")
    if not now < deadline <= float_info.max:
        raise StateError("invalid lease duration")
    return deadline


class State:
    def __init__(self, root, clock=time.time):
        self.root = Path(root).absolute()
        self.clock = lambda: _time(clock())
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, objective TEXT, status TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                run TEXT, id TEXT, spec TEXT, status TEXT, attempts INTEGER DEFAULT 0,
                token TEXT UNIQUE, expires REAL, result TEXT DEFAULT 'null', checkpoint TEXT DEFAULT 'null',
                PRIMARY KEY(run,id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS events(
                seq INTEGER PRIMARY KEY, run TEXT, job TEXT, kind TEXT, at REAL, data TEXT)""")

            db.execute("CREATE INDEX IF NOT EXISTS events_run ON events(run)")
            db.execute("CREATE INDEX IF NOT EXISTS jobs_status_expires ON jobs(status,expires)")

    @contextmanager
    def transaction(self):
        try:
            path = _storage(self.root)
            with closing(sqlite3.connect(path, timeout=10)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA temp_store=MEMORY")
                db.execute("BEGIN IMMEDIATE")
                yield db
        except (OSError, sqlite3.Error) as exc:
            raise StateError(f"unsafe storage or database error: {exc}") from exc

    def create(self, run, objective, jobs, *, approval=None):
        _validate(run, objective, jobs)
        objective = _encode(objective)
        specs = [_encode(spec) for spec in jobs]
        with self.transaction() as db:
            old = db.execute("SELECT objective FROM runs WHERE id=?", (run,)).fetchone()
            if old:
                saved = db.execute("SELECT spec FROM jobs WHERE run=? ORDER BY rowid", (run,))
                if old[0] != objective or [row[0] for row in saved] != specs:
                    raise StateError("run inputs changed")
                if approval is not None:
                    first = db.execute("SELECT data FROM events WHERE run=? AND kind='created' ORDER BY seq",
                                       (run,)).fetchone()
                    if not first or first[0] != _encode(approval):
                        raise StateError("run approval or source changed, use a new run id")
                return
            db.execute("INSERT INTO runs VALUES (?,?,'active')", (run, objective))
            db.executemany("INSERT INTO jobs(run,id,spec,status) VALUES (?,?,?,'pending')",
                           [(run, spec["id"], data) for spec, data in zip(jobs, specs)])
            _event(db, run, None, "created", self.clock(), approval)

    def get(self, run, *, proof=False):
        with self.transaction() as db:
            row = _run(db, run)
            _expire(db, self.clock())
            jobs = [dict(j) for j in db.execute("SELECT * FROM jobs WHERE run=? ORDER BY rowid", (run,))]
            for job in jobs:
                for key in ("spec", "result", "checkpoint"):
                    job[key] = json.loads(job[key])
            record = dict(row, objective=json.loads(row["objective"]), jobs=jobs)
            if proof:
                # Read the receipts and jobs under the same lock, excluding worker telemetry.
                rows = db.execute("""SELECT job,data FROM events WHERE run=?
                                     AND kind IN ('created','succeeded') ORDER BY seq""", (run,))
                record["receipts"] = {key: json.loads(data) for key, data in rows}
            return record

    def events(self, run):
        with self.transaction() as db:
            _run(db, run)
            rows = db.execute("SELECT * FROM events WHERE run=? ORDER BY seq", (run,))
            return [dict(row, data=json.loads(row["data"])) for row in rows]

    def record(self, run, kind, data):
        with self.transaction() as db:
            _run(db, run)
            _event(db, run, None, kind, self.clock(), data)

    def control(self, run, status):
        with self.transaction() as db:
            old = _run(db, run)["status"]
            if status not in ("active", "paused", "stopped", "blocked") or old == "stopped":
                raise StateError("invalid run transition")
            db.execute("UPDATE runs SET status=? WHERE id=?", (status, run))
            _event(db, run, None, status, self.clock())

    def expire(self):
        with self.transaction() as db:
            return _expire(db, self.clock())

    def claim(self, run, job, ttl=60, *, width=1, allow_agent=False, expected=None):
        with self.transaction() as db:
            now = self.clock()
            deadline = _deadline(now, ttl)
            _expire(db, now)
            row = _job(db, run, job)
            owner = _run(db, run)
            if owner["status"] != "active" or row["status"] != "pending":
                return None
            spec = json.loads(row["spec"])
            if any(_job(db, run, dep)["status"] != "succeeded" for dep in spec.get("deps", [])):
                return None
            wanted = set(map(str.casefold, spec.get("resources", [])))
            for other in db.execute("SELECT spec FROM jobs WHERE status IN ('claimed','uncertain')"):
                if wanted.intersection(map(str.casefold, json.loads(other[0]).get("resources", []))):
                    return None
            objective = json.loads(owner["objective"])
            if expected is not None and (objective != expected["objective"] or
                    row["attempts"] != expected["attempts"]):
                return None
            if "jobs" in objective:
                from . import budget
                if not budget.reserve(db, run, job, now, objective, spec, width, allow_agent):
                    return None
            token = secrets.token_hex(16)
            db.execute("""UPDATE jobs SET status='claimed', token=?, expires=?, attempts=attempts+1
                          WHERE run=? AND id=?""", (token, deadline, run, job))
            _event(db, run, job, "claimed", now, {"token": token, "expires": deadline})
            return token

    @contextmanager
    def _live(self, run, job, token):
        with self.transaction() as db:
            now = self.clock()
            _expire(db, now)
            row = _job(db, run, job)
            if row["status"] == "claimed" and token == row["token"]:
                yield db, now
                return
        raise StateError("stale or expired claim")

    def renew(self, run, job, token, ttl=60):
        with self._live(run, job, token) as (db, now):
            deadline = _deadline(now, ttl)
            db.execute("UPDATE jobs SET expires=? WHERE run=? AND id=?", (deadline, run, job))
            _event(db, run, job, "renewed", now, {"expires": deadline})
            return deadline

    def checkpoint(self, run, job, token, data):
        with self._live(run, job, token) as (db, now):
            db.execute("UPDATE jobs SET checkpoint=? WHERE run=? AND id=?", (_encode(data), run, job))
            _event(db, run, job, "checkpoint", now, {"token": token})

    def hold(self, run, job, token):
        """Keep the claim and its resources until an uncertain launch is reconciled."""
        with self._live(run, job, token) as (db, now):
            db.execute("UPDATE jobs SET status='uncertain' WHERE run=? AND id=?", (run, job))
            _event(db, run, job, "uncertain", now,
                   {"token": token, "attempt": _job(db, run, job)["attempts"], "reason": "adapter interrupted"})

    def finish(self, run, job, token, status, result, *, evaluation=None, usage=None):
        if status not in ("succeeded", "failed", "blocked"):
            raise StateError("invalid finish status")
        with self._live(run, job, token) as (db, now):
            db.execute("UPDATE jobs SET status=?, result=?, expires=NULL WHERE run=? AND id=?",
                       (status, _encode(result), run, job))
            data = {"token": token}
            if status in ("blocked", "failed") and isinstance(result, dict):
                data.update(attempt=_job(db, run, job)["attempts"], reason=result.get("error", status),
                            retryable=result.get("retryable") is True)
            if evaluation is not None:
                data["evaluation"] = evaluation
            if usage is not None:
                _event(db, run, job, "measurement", now, usage)
            _event(db, run, job, status, now, data)

    def reconcile(self, run, job, token, status, evidence):
        if not isinstance(evidence, (str, dict)) or not evidence or not str(evidence).strip():
            raise StateError("reconciliation requires evidence")
        with self.transaction() as db:
            now = self.clock()
            _expire(db, now)
            row = _job(db, run, job)
            allowed = {"uncertain": ("pending", "succeeded", "failed"),
                       "failed": ("pending",), "blocked": ("pending",)}
            if not token or token != row["token"] or status not in allowed.get(row["status"], ()):
                raise StateError("stale claim or invalid reconciliation")
            result = None if status == "pending" else evidence
            db.execute("""UPDATE jobs SET status=?, result=?, expires=NULL,
                          token=CASE WHEN ?='pending' THEN NULL ELSE token END
                          WHERE run=? AND id=?""", (status, _encode(result), status, run, job))
            _event(db, run, job, "reconciled", now, {"token": token, "status": status, "evidence": evidence})
