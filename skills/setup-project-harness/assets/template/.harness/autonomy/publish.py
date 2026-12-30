"""Compile verified text for local review. A published directory is immutable."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile

from . import scheduler
from .state import StateError, _link, _name


def _verified(state, run):
    record, _ = scheduler._snapshot(state, run)
    if (record["status"] != "succeeded" or record["stale"] or
            set(record["verified"]) != {j["id"] for j in record["jobs"]}):
        raise StateError("review bundle requires verified completion")
    return record


def _compile(record):
    run = record["id"]
    jobs = record["jobs"]
    private = [j["token"] for j in jobs] + [j["spec"]["prompt"] for j in jobs if j["spec"]["kind"] == "draft"]
    files = {}
    entries = []
    report = [f"Project Harness / {run}\nLocal draft for human review\n\nContents\n"]
    # Use numbered paths even for case-distinct IDs and Windows device names.
    for number, job in enumerate(jobs, 1):
        key = job["id"]
        kind = job["spec"]["kind"]
        result = job["result"]
        text = result["text"]
        if any(value in text for value in private):
            raise StateError("output contains private run data")
        proof = result["manifest"]
        filename = f"job-{number:03}.txt"
        files[filename] = text.encode()
        entries.append({"id": key, "kind": kind, "file": filename, "sha256": proof["output"],
                        "attempt": proof["attempt"], "source": proof["source"],
                        "evaluation": record["verified"][key], "deps": proof["deps"]})
        inputs = ", ".join(job["spec"].get("deps", [])) or "none"
        report.append(f"{number:03}  {key} ({kind})  Inputs: {inputs}\n")
    consumed = {key for entry in entries for key in entry["deps"]}
    report.append("\nFinal outputs\n")
    for entry in entries:
        if entry["id"] not in consumed:
            report.append(f"\n--- {entry['id']} ---\n")
            report.append(files[entry["file"]].decode() + "\n")
    files["report.txt"] = "".join(report).encode()
    manifest = {"run": run, "objective_sha256": record["approval"]["objective"], "jobs": entries,
                "report_sha256": sha256(files["report.txt"]).hexdigest()}
    files["manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    return files


def _matches(folder, files):
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISDIR(info.st_mode) or _link(info) or folder.resolve(strict=True) != folder
            or {path.name for path in folder.iterdir()} != set(files)):
        raise StateError("unsafe or changed review directory")
    for name, expected in files.items():
        path = folder / name
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or _link(info) or info.st_nlink != 1
                or info.st_size != len(expected)):
            raise StateError("unsafe or changed review file")
        with path.open("rb") as stream:
            if stream.read(len(expected) + 1) != expected:
                raise StateError("changed review file")
    return True


def publish(state, run):
    """Return a relative path and digests, or fail without replacing old evidence."""
    _name(run)
    record = _verified(state, run)
    files = _compile(record)
    base = state.root / ".harness/local/autonomy"
    target = base / f"review-{run}-{sha256(run.encode()).hexdigest()[:12]}"
    try:
        if not _matches(target, files):
            # A killed writer can leave an ignored staging directory. No reader
            # uses it, and a retry builds independently from the saved receipts.
            with tempfile.TemporaryDirectory(dir=base, prefix=".draft-") as directory:
                stage = Path(directory)
                for name, data in files.items():
                    with (stage / name).open("xb") as stream:
                        stream.write(data)
                        stream.flush()
                        os.fsync(stream.fileno())
                if not _matches(stage, files) or _verified(state, run)["verified"] != record["verified"]:
                    raise StateError("review inputs changed while compiling")
                # Serialize installation against stop/pause and racing publishers.
                with state.transaction() as db:
                    if db.execute("SELECT status FROM runs WHERE id=?", (run,)).fetchone()[0] != "active":
                        raise StateError("run no longer active")
                    if not _matches(target, files):
                        stage.rename(target)
        if not _matches(target, files) or _verified(state, run)["verified"] != record["verified"]:
            raise StateError("review inputs changed before delivery")
    except OSError as exc:
        raise StateError("review bundle storage unavailable") from exc
    return {"path": target.relative_to(state.root).as_posix(),
            "manifest_sha256": sha256(files["manifest.json"]).hexdigest(),
            "report_sha256": sha256(files["report.txt"]).hexdigest()}
