"""Bind approved inputs and independently replay the exact text acceptance rules."""
from graphlib import TopologicalSorter
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess

from .runtime import MAX_BYTES
from .state import StateError, _link


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _revision(root):
    if not (root / ".git").exists():
        return "unversioned"
    try:
        options = dict(cwd=root, env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                       stderr=subprocess.DEVNULL, timeout=5)
        head = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"],
                              stdout=subprocess.PIPE, **options)
        if head.returncode == 1:
            branch = subprocess.check_output(["git", "symbolic-ref", "--quiet", "HEAD"], **options)
            return "unborn:" + branch.decode("utf-8").strip()
        head.check_returncode()
        return head.stdout.decode("ascii").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise StateError("source revision unavailable") from exc


def _read_source(path, info, remaining):
    if not stat.S_ISREG(info.st_mode) or info.st_size > remaining:
        raise StateError("invalid or oversized source snapshot")
    with open(path, "rb") as source:
        data = source.read(info.st_size + 1)
    if len(data) != info.st_size:
        raise StateError("source size changed during verification")
    return data


def _inspect(root, path):
    """Restrict both manifest paths and runtime inputs to the project."""
    if not isinstance(path, str) or "\\" in path or ":" in path or "\0" in path:
        raise StateError("invalid source path")
    target = root
    for part in path.split("/"):
        if not part or part.endswith((" ", ".")) or part.casefold() == ".git":
            raise StateError("unsafe source path")
        target /= part
        try:
            info = target.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        if stat.S_ISLNK(info.st_mode) or _link(info):
            raise StateError("redirected source input")
    return info


def _inputs(root, scopes):
    """Hash executable inputs, plus the records read by each requested adapter."""
    tools, files = {}, {}
    remaining = 32 * 1024 * 1024
    entries = 8192

    def capture(path, target):
        nonlocal remaining, entries
        entries -= 1
        if entries < 0:
            raise StateError("source snapshot exceeds entry limit")
        info = _inspect(root, path)
        if info is None:
            return None
        data = _read_source(root / path, info, remaining)
        target[path] = sha256(data).hexdigest()
        remaining -= len(data)
        return data

    def scan(folder, suffix, target):
        info = _inspect(root, folder)
        if info is not None:
            for item in (root / folder).iterdir():
                if item.name.lower().endswith(suffix):
                    capture(f"{folder}/{item.name}", target)

    scan(".harness", ".py", tools)
    scan(".harness/autonomy", ".py", tools)
    for scope in scopes:
        if scope.startswith("context/") and "check" not in scopes:
            path = ".harness/tasks/" + scope.split("/")[1] + ".md"
            if path not in files:
                capture(path, files)
            if scope.endswith("/role") and ".harness/manifest.json" not in files:
                capture(".harness/manifest.json", files)
    if "check" in scopes:
        for name in ("AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md"):
            capture(name, files)
        capture(".harness/project.json", files)
        capture(".harness/gates.json", files)
        scan(".harness/tasks", ".md", files)
        manifest = capture(".harness/manifest.json", files)
        if manifest is not None:
            try:
                record = json.loads(manifest)
            except RecursionError as exc:
                raise StateError("installation manifest nested too deeply") from exc
            if not isinstance(record, dict) or not isinstance(record.get("files"), dict):
                raise StateError("invalid installation manifest")
            for path in record["files"]:
                if path not in tools and path not in files:
                    capture(path, files)
    return digest(tools), files


def _scope(job):
    kind = job["kind"]
    if kind in ("context", "gate"):
        return kind + "/" + job["task"] + ("/role" if "role" in job else "")
    return kind


def approval(root, objective, *, replay=False):
    revision = _revision(root)
    scopes = {_scope(job) for job in objective["jobs"]}
    tools, files = _inputs(root, scopes)
    sources = {}
    replay_inputs = None
    for scope in sorted(scopes):
        extra = None
        if scope == "check":
            extra = files
        elif scope.startswith("context/"):
            path = ".harness/tasks/" + scope.split("/")[1] + ".md"
            extra = files.get(path)
            if scope.endswith("/role"):
                extra = [extra, files.get(".harness/manifest.json")]
        elif scope.startswith("gate/"):
            import gates

            try:
                replay_inputs = replay_inputs or gates.Replay()
                extra = gates.verify(scope.split("/")[1], root=root, replay=replay_inputs)
            except (ValueError, OSError, KeyError, TypeError, RecursionError):
                if not replay:
                    raise
                # An invalidated gate must remain inspectable and block dependent work.
                extra = None
        sources[scope] = {"revision": revision, "inputs": digest([tools, extra])}
    return {"objective": digest(objective), "sources": sources}


class Rejected(ValueError):
    """A fixed diagnostic with no model output or private fragments."""


def evaluate(approved, job, token, attempt, deps, text):
    if (not isinstance(text, str) or not text.strip() or "\0" in text or len(text.encode()) > MAX_BYTES):
        raise Rejected("invalid output")
    if any(fragment not in text for fragment in job.get("requires", [])):
        raise Rejected("required text missing")
    if any(fragment in text for fragment in job.get("forbids", [])):
        raise Rejected("forbidden text present")
    manifest = {"objective": approved["objective"], "source": approved["sources"][_scope(job)],
                "job": job["id"], "token": token, "attempt": attempt,
                "deps": {key: deps[key] for key in job.get("deps", [])},
                "output": sha256(text.encode()).hexdigest()}
    return {"text": text, "manifest": manifest}


def verify(root, record):
    """Derive the trusted view in dependency order without rewriting historical rows."""
    current = approval(root, record["objective"], replay=True)
    receipts = record["receipts"]
    saved = receipts.get(None)
    if not isinstance(saved, dict) or not isinstance(saved.get("sources"), dict):
        saved = {"sources": {}}
    jobs = {j["id"]: j for j in record["jobs"]}
    graph = {key: j["spec"].get("deps", []) for key, j in jobs.items()}
    verified = {}
    stale = set()
    for key in TopologicalSorter(graph).static_order():
        job = jobs[key]
        spec = job["spec"]
        scope = _scope(spec)
        if (saved.get("objective") != current["objective"] or
                saved["sources"].get(scope) != current["sources"][scope]):
            stale.add(key)
        if job["status"] != "succeeded":
            continue
        try:
            expected = evaluate(current, spec, job["token"], job["attempts"], verified, job["result"]["text"])
            proof = digest(expected["manifest"])
            if (key not in stale and job["result"].keys() == expected.keys() and
                    digest(job["result"]["manifest"]) == proof and
                    receipts.get(key) == {"token": job["token"], "evaluation": proof}):
                verified[key] = proof
                continue
        except (ValueError, KeyError, TypeError):
            pass
        stale.add(key)
        job["status"] = "blocked"
    return current, verified, stale
