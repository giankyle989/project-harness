"""Declarative local review gates. Reviewer names are attestations, not authentication."""
from hashlib import sha256
import json
import ntpath
from pathlib import Path, PureWindowsPath
import re
import secrets
import tempfile

from harness import ROOT, inside, key, require, task_record


POLICY = ".harness/gates.json"
LOCAL = ".harness/local/gates"


def _unique(items):
    result = {}
    for name, value in items:
        require(name not in result, "Duplicate field in gate JSON")
        result[name] = value
    return result


def _read(path, limit):
    require(path.is_file(), f"Missing gate input {path}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, f"Gate input exceeds {limit} bytes: {path}")
    return data


def _identifier(name):
    require(isinstance(name, str), "Expected a gate identifier")
    return key(name).casefold().replace("-", "_")


def _reserved(part):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def _policy(root, task=None):
    path = inside(POLICY, root)
    if not path.exists():
        return None
    data = _read(path, 65536)
    return _parse(root, data, task)


def _parse(root, data, task=None):
    policy = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
    require(isinstance(policy, dict) and policy.keys() == {"owner", "sources", "stages"},
            f"Expected owner, sources and stages in {POLICY}")
    owner = _identifier(policy["owner"])
    used = set()

    def paths(items, maximum):
        require(isinstance(items, list) and 1 <= len(items) <= maximum,
                f"Expected 1-{maximum} gate file paths")
        resolved = []
        for item in items:
            require(isinstance(item, str) and item.isprintable() and len(item) <= 512,
                    "Expected a printable gate file path")
            name = item.replace("{task}", task or "{task}")
            parts = name.split("/")
            require(not any(part.endswith((" ", ".")) or _reserved(part) for part in parts),
                    f"Unsafe gate path {name}")
            inside(name, root)
            folded = name.casefold()
            require(folded != POLICY and not folded.startswith((LOCAL + "/", ".harness/tasks/"))
                    and folded not in used, f"Reserved or duplicate gate path {name}")
            used.add(folded)
            resolved.append(name)
        return resolved

    policy["sources"] = paths(policy["sources"], 64)
    stages = policy["stages"]
    require(isinstance(stages, list) and 1 <= len(stages) <= 32, "Expected 1-32 gate stages")
    seen = set()
    for stage in stages:
        core = {"id", "reviewer", "evidence"}
        require(isinstance(stage, dict) and core <= stage.keys() <= core | {"requires", "requires_lines", "forbids"},
                "Expected stage id, reviewer, evidence and optional requires/requires_lines/forbids")
        name = _identifier(stage["id"])
        require(name not in seen, "Duplicate gate stage")
        seen.add(name)
        require(_identifier(stage["reviewer"]) != owner, "Reviewer must be independent of owner")
        stage["evidence"] = paths(stage["evidence"], 32)
        for field in ("requires", "requires_lines", "forbids"):
            terms = stage.get(field, [])
            require(isinstance(terms, list) and len(terms) <= 64
                    and all(isinstance(t, str) and t.strip() and "\0" not in t for t in terms),
                    f"Expected at most 64 nonempty text fragments for {field}")
            if field == "requires_lines":
                require(all("\r" not in t and "\n" not in t for t in terms),
                        "Expected single lines in requires_lines")
    policy["sha256"] = sha256(data).hexdigest()
    return policy


def _init(args):
    folder = ".harness/local/proof/{task}"
    stages = [
        dict(id="test", reviewer=args.reviewer, evidence=[f"{folder}/tests.txt"],
             requires_lines=["FAILURE CASE PASS", "CONTROL PASS"], forbids=["FAIL:"]),
        dict(id="review", reviewer=args.reviewer, evidence=[f"{folder}/review.txt"],
             requires_lines=["APPROVED"], forbids=["REJECTED", "NOT APPROVED", "UNAPPROVED"]),
    ]
    preview = json.dumps(dict(owner=args.owner, sources=args.source, stages=stages), indent=2) + "\n"
    data = preview.encode()
    require(len(data) <= 65536, "Gate policy exceeds 65536 bytes")
    _parse(ROOT, data)
    if args.apply:
        with inside(POLICY, ROOT).open("xb") as stream:
            stream.write(data)
        print(f"Created {POLICY}. Collect evidence and request independent review.")
    else:
        print(preview, end="")


def validate():
    """Check policy shape and paths without requiring future artifacts."""
    _policy(ROOT)


def summary(task):
    policy = _policy(ROOT, key(task))
    if not policy:
        return ""
    stages = policy["stages"]
    return f"- Gates | {' -> '.join(s['id'] for s in stages)}. Run gate status {task}."


class Replay:
    """Bound disk reads across gate jobs. Never reuse between verification passes."""

    def __init__(self):
        self.remaining = 32 * 1024 * 1024
        self.sources = {}

    def read(self, path):
        require(path.is_file(), f"Missing gate input {path}")
        size = path.stat().st_size
        require(size <= self.remaining, "Gate inputs exceed 32 MiB per verification")
        data = _read(path, min(size, 1024 * 1024))
        self.remaining -= len(data)
        return data

    def source(self, path):
        if path not in self.sources:
            require(path.is_file(), f"Missing gate source {path}")
            size = path.stat().st_size
            require(size <= self.remaining, "Gate inputs exceed 32 MiB per verification")
            digest = sha256()
            with path.open("rb") as stream:
                while data := stream.read(256 * 1024):
                    self.remaining -= len(data)
                    require(self.remaining >= 0, "Gate inputs exceed 32 MiB per verification")
                    digest.update(data)
            self.sources[path] = digest.hexdigest()
        return self.sources[path]


def _snapshot(root, task, policy, replay):
    sources = {}
    for name in [f".harness/tasks/{task}.md", *policy["sources"]]:
        sources[name] = replay.source(inside(name, root))
    task_record(task, root)
    return dict(task=task, policy=policy["sha256"], sources=sources)


def _evidence(root, stage, replay):
    hashes = {}
    missing = set(stage.get("requires", []))
    lines = set(stage.get("requires_lines", []))
    for name in stage["evidence"]:
        data = replay.read(inside(name, root))
        text = data.decode("utf-8-sig")
        require(text.strip() and "\0" not in text, f"Invalid or blank evidence {name}")
        require(not any(t in text for t in stage.get("forbids", [])),
                f"Forbidden text in evidence {name}")
        missing = {t for t in missing if t not in text}
        if lines:
            lines.difference_update(text.replace("\r\n", "\n").split("\n"))
        hashes[name] = sha256(data).hexdigest()
    require(not missing and not lines, f"Required evidence text missing for {stage['id']}")
    return hashes


def _save(path, receipt):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(json.dumps(receipt, sort_keys=True, indent=2).encode())
            stream.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _replay(root, task, *, stage_id=None, reviewer=None, status=False, replay=None):
    replay = replay or Replay()
    policy = _policy(root, key(task))
    require(policy, f"Configure {POLICY} first")
    stages = policy["stages"]
    if stage_id is not None:
        target = next((s for s in stages if s["id"] == stage_id), None)
        require(target, f"Unknown gate stage {stage_id}")
        require(reviewer == target["reviewer"], f"Expected assigned reviewer {target['reviewer']}")
    snapshot = _snapshot(root, task, policy, replay)
    previous = None
    blocked = False
    for stage in stages:
        name = stage["id"]
        if status:
            print(f"{name} | {stage['reviewer']} | {', '.join(stage['evidence'])}")
            if blocked:
                print("  BLOCKED by earlier stage")
                continue
        try:
            path = inside(f"{LOCAL}/{task}/{name}.json", root)
            if name == stage_id:
                # A new review always invalidates the previous chain of successors.
                review = secrets.token_hex(16)
            else:
                require(path.is_file(), f"Missing gate receipt for {name}")
                saved = json.loads(replay.read(path), object_pairs_hook=_unique)
                require(isinstance(saved, dict) and isinstance(saved.get("review"), str)
                        and re.fullmatch("[a-f0-9]{32}", saved["review"]), f"Invalid receipt for {name}")
                review = saved["review"]
            record = dict(**snapshot, stage=name, reviewer=stage["reviewer"], review=review,
                          previous=previous, evidence=_evidence(root, stage, replay))
            proof = sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
            receipt = dict(**record, digest=proof)
            if name == stage_id:
                _save(path, receipt)
                print(f"PASS {task} {name} by {reviewer}. Later stages require fresh review.")
                return
            require(saved == receipt, f"Stale or changed gate receipt for {name}. Repeat review.")
            previous = proof
            if status:
                print("  PASS")
        except (OSError, ValueError) as exc:
            if not status:
                raise
            print(f"  PENDING | {exc}")
            blocked = True
    return previous


def verify(task, root=None, *, replay=None):
    """Return a stable digest of the complete current proof, or fail closed."""
    root = ROOT if root is None else Path(root).absolute()
    require(root.resolve(strict=True) == root, "Redirected gate root")
    return _replay(root, task, replay=replay)


def register(commands):
    parser = commands.add_parser("gate", help="Inspect, attest or verify project review gates.")
    actions = parser.add_subparsers(dest="operation", required=True)
    init = actions.add_parser("init", help="Preview a starter policy. Add --apply to create it once.",
                              allow_abbrev=False)
    init.add_argument("--owner", required=True, type=key)
    init.add_argument("--reviewer", required=True, type=key)
    init.add_argument("--source", required=True, action="append", help="Project-relative file. Repeat as needed.")
    init.add_argument("--apply", action="store_true")
    for name in ("status", "pass", "verify"):
        action = actions.add_parser(name, allow_abbrev=False)
        action.add_argument("task", type=key)
        if name == "pass":
            action.add_argument("stage", type=key)
            action.add_argument("--reviewer", required=True, type=key)


def run(args):
    if args.operation == "init":
        _init(args)
    elif args.operation == "status":
        _replay(ROOT, args.task, status=True)
    elif args.operation == "pass":
        _replay(ROOT, args.task, stage_id=args.stage, reviewer=args.reviewer)
    else:
        print(f"PASS gates {args.task} {verify(args.task)}")
