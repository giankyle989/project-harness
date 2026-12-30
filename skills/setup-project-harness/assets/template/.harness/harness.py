"""Offline project workflow. Requires Python 3.11+. Run from any directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SECTIONS = ("Specification", "Plan", "Evidence", "Handoff")
ROLES = {
    "ph_scout": "Map affected files and risks read-only before implementation.",
    "ph_builder": "Implement only the assigned files after scope and checks are agreed.",
    "ph_verifier": "Exercise failure and control independently. Write only allocated tests.",
    "ph_reviewer": "Review the integrated diff and evidence independently, read-only.",
}
STAFF = {
    "trivial": (),
    "isolated": ("ph_reviewer",),
    "small": ("ph_builder", "ph_reviewer"),
    "broad": tuple(ROLES),
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def key(value):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value)
            and not re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", value, re.I),
            "Use a portable 1-64 character task ID starting with a letter or digit, then letters, digits, _ or -.")
    return value


def inside(relative, root=ROOT):
    """Reject ambiguous paths and links, including redirected parent directories."""
    path = root
    for part in relative.split("/"):
        require(part not in ("", ".", "..") and "\\" not in part and ":" not in part
                and part.lower() != ".git", f"Unsafe path {relative}")
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
                f"Unsafe or redirected path {relative}")
    return path


def git(*args):
    require((ROOT / ".git").exists(), "No Git checkout here. Worktrees need a Git repository.")
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args], cwd=ROOT,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        capture_output=True, encoding="utf-8", errors="replace")
    require(result.returncode == 0, result.stderr.strip() or "Git command failed")
    return result.stdout.rstrip("\n")


def revision():
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        return "Unversioned or Git unavailable. Record the starting snapshot."
    lines = git("status", "-sb", "--porcelain=v2", "--untracked-files=no").splitlines()
    return lines[0].removeprefix("# branch.oid ") + " on " + lines[1].removeprefix("# branch.head ")


def profiles(manifest):
    clients = manifest.get("clients", ["codex"])
    require(isinstance(clients, list) and clients
            and all(item in ("codex", "claude", "portable") for item in clients)
            and len(set(clients)) == len(clients), "Invalid clients")
    entries = manifest.get("specialists", [])
    require(isinstance(entries, list) and len(entries) <= 6, "Invalid specialists")
    roles = {}
    for item in entries:
        require(isinstance(item, dict), "Invalid specialist")
        name = item.get("id")
        require(isinstance(name, str) and re.fullmatch(r"ph_[a-z][a-z0-9_]{0,48}", name)
                and name not in ROLES and name not in roles, "Invalid or duplicate specialist ID")
        for field in ("title", "description", "keywords", "evidence"):
            values = [item.get(field)] if field in ("title", "description") else item.get(field)
            require(isinstance(values, list) and 1 <= len(values) <= 64
                    and all(isinstance(v, str) and v.strip() and v.isprintable() and len(v) <= 512
                            for v in values), f"Invalid {field} for {name}")
        roles[name] = item
    return clients, roles


def role_name(role, clients):
    return role.replace("_", "-") if clients == ["claude"] else role


def recommend(roles, brief, focus):
    """Choose at most one builder. Break keyword ties by stable role ID."""
    if focus == "generic":
        return None
    if focus is not None:
        name = focus.lower().replace("-", "_")
        if not name.startswith("ph_"):
            name = "ph_" + name
        require(name in roles, "Unknown focus. See status for installed specialists or use generic.")
        return roles[name]
    best, score = None, 0
    for name, role in sorted(roles.items()):
        matches = 0
        for word in set(role["keywords"]):
            prefix = "" if word.startswith(".") else r"(?<![a-z0-9])"
            if re.search(prefix + re.escape(word) + r"(?![a-z0-9])", brief, re.I):
                matches += 1
        if matches > score:
            best, score = role, matches
    return best


def assignments(args, clients, choice):
    if args.risk == "trivial":
        return "- Lead self-review for trivial work."
    lines = []
    if "claude" in clients and len(clients) > 1:
        lines.append("- Claude Code | Replace underscores with hyphens in role names.")
    if choice:
        skill = choice["id"].replace("_", "-")
        if args.risk == "isolated":
            lines.append(f"- Suggested lead skill | {skill}")
    for role in STAFF[args.risk]:
        if role == "ph_builder" and choice:
            lines.append(f"- {role_name(choice['id'], clients)} | {skill} | {choice['description']}")
        else:
            lines.append(f"- {role_name(role, clients)} | {ROLES[role]}")
    return "\n".join(lines)


def plan(args):
    import gates

    stages = gates.summary(args.task)
    brief = " ".join(args.brief.split())
    require(brief, "Supply a nonempty brief.")
    manifest = read_config("manifest")
    clients, roles = profiles(manifest)
    choice = recommend(roles, brief, args.focus)
    lines = assignments(args, clients, choice)
    if stages:
        lines += "\n" + stages
    contract = {"proof": "Describe the observable success and exclusions.",
                "failure": "Reproduce the issue or identify an adverse case.",
                "control": "Identify behavior that must stay unchanged."}
    if choice and choice["id"].startswith("ph_local_") and args.risk != "trivial":
        rules = manifest.get("specialties", [])
        require(isinstance(rules, list), "Invalid specialty list")
        matches = [r for r in rules if isinstance(r, dict) and r.get("name") == choice["id"].removeprefix("ph_local_")]
        require(len(matches) == 1, "Missing or duplicate specialty definition")
        for field in contract:
            value = matches[0].get(field)
            require(isinstance(value, str) and value.strip() and value.isprintable() and len(value) <= 256,
                    "Invalid specialty text")
            contract[field] = value
    record = f"""# Task {args.task}

## Specification
- Scope | {brief}
- Acceptance | {contract['proof']}
- Failure | {contract['failure']}
- Control | {contract['control']}

## Plan
- Starting revision | {revision()}
- Risk | {args.risk}
- Owner | Lead coordinates and integrates. Record the checkout and branch.
- Files | Assign one writer per file before editing.
- First check | Establish baseline and record the failure and control.
- Dependencies | Resolve inputs and ownership before dispatch. Review after integration.
- Expected result | Meet acceptance and preserve the control.
- Stop | Pause on conflicts, missing inputs or unsafe side effects.
{lines}

## Evidence
Record checks, results, failures, review and unresolved risks here.

## Handoff
Draft. Complete the specification and assignments before work begins.
"""
    if args.save:
        path = inside(f".harness/tasks/{args.task}.md")
        path.parent.mkdir(exist_ok=True)
        require(all(p.name.casefold() != path.name.casefold() for p in path.parent.iterdir()),
                "Task already exists. Update the existing record in place.")
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(record)
        print(f"Saved {path.relative_to(ROOT)}")
    else:
        print(record, end="")


def task_record(task, root=ROOT):
    text = inside(f".harness/tasks/{key(task)}.md", root).read_text(encoding="utf-8-sig")
    require(text.split("\n", 1)[0] == f"# Task {task}", f"Expected # Task {task}")
    parts = re.split(r"^## (.+)$", text, flags=re.M)
    for heading in SECTIONS:
        matches = [content for name, content in zip(parts[1::2], parts[2::2]) if name == heading]
        require(len(matches) == 1 and matches[0].strip(), f"{task} needs one nonempty ## {heading}")
    return text


def context(args):
    require(100 <= args.budget <= 1000, "Choose a budget of 100-1000 words.")
    lines = task_record(args.task).splitlines()
    chosen = []
    if args.role is not None:
        role = args.role.replace("-", "_")
        require(re.fullmatch(r"ph_[a-z][a-z0-9_]{0,48}", role), "Invalid role name.")
        _, active = profiles(read_config("manifest"))
        require(role in ROLES or role in active, "Unknown or retired role. Read the task without --role and replan.")
        in_plan = False
        filtered = []
        for line in lines:
            if line.startswith("## "):
                in_plan = line == "## Plan"
            row = re.match(r"^- (ph[_-][a-z][a-z0-9_-]*)\s*\|\s*\S", line)
            if row:
                if in_plan and row[1].replace("-", "_") == role:
                    chosen.append(line)
            else:
                filtered.append(line)
        require(len(chosen) == 1, "Expected exactly one assignment for this role in Plan.")
        lines = filtered
    start = lines.index("## Handoff")
    # Put the task contract before lengthy handoff history in a role-specific brief.
    if chosen and lines.index("## Specification") < lines.index("## Plan") < start:
        end = lines.index("## Plan")
        lines = [lines[0], *chosen, *lines[1:end], *lines[start:], *lines[end:start]]
    else:
        lines = [lines[0], *chosen, *lines[start:], *lines[1:start]]
    text = "\n".join(lines)
    # Bound even minified data or an unbroken log line without scanning every word.
    for n, word in enumerate(re.finditer(r"\S+", text), 1):
        if n == args.budget:
            boundary = word.start()
        if n > args.budget:
            text = text[:boundary] + "[truncated]"
            break
    raw = text.encode()
    if len(raw) > 32768:
        text = raw[:32756].decode("utf-8", "ignore").rstrip() + "[truncated]"
    print(text)


def digest(data):
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def read_config(name):
    data = json.loads(inside(f".harness/{name}.json").read_text(encoding="utf-8-sig"))
    require(isinstance(data, dict), f"Expected an object in {name}.json")
    return data


def tasks():
    folder = inside(".harness/tasks")
    if not folder.exists():
        return []
    names = sorted(p.stem for p in folder.iterdir() if p.suffix.lower() == ".md")
    require(len(set(n.casefold() for n in names)) == len(names), "Duplicate task IDs")
    return names


def check(task=None):
    import gates

    manifest = read_config("manifest")
    files = manifest.get("files")
    require(isinstance(manifest.get("version"), str) and manifest["version"]
            and isinstance(files, dict) and ".harness/harness.py" in files, "Invalid manifest")
    for name, expected in files.items():
        path = inside(name)
        require(path.is_file() and digest(path.read_bytes()) == expected, f"Missing or changed file {name}")
    clients, _ = profiles(manifest)
    blocks = manifest.get("instructions", {"AGENTS.md": manifest.get("instructions_sha256")})
    require(isinstance(blocks, dict)
            and blocks.keys() <= {"AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md"}
            and ("AGENTS.md" in blocks) == (clients != ["claude"])
            and len(blocks.keys() & {"CLAUDE.md", ".claude/CLAUDE.md"}) == int("claude" in clients),
            "Invalid instruction paths for installed clients")
    begin, end = b"<!-- project-harness:begin -->", b"<!-- project-harness:end -->"
    for name, expected in blocks.items():
        data = inside(name).read_bytes()
        require(data.count(begin) == data.count(end) == 1 and data.index(begin) < data.index(end),
                f"Expected exactly one intact managed block in {name}")
        block = data[data.index(begin):data.index(end) + len(end)]
        require(digest(block) == expected, f"Changed instructions in {name}")
    config = read_config("project")
    for field in ("stack", "checks"):
        require(isinstance(config.get(field), list) and all(isinstance(x, str) for x in config[field]),
                f"Expected a list of strings for project.json {field}")
    gates.validate()
    records = tasks()
    for name in records:
        task_record(name)
    if task:
        print(f"PASS gates {task} {gates.verify(task)}")
    print(f"PASS harness integrity ({len(files)} files) and task structure ({len(records)} records). "
          "Project checks were not executed.")


def worktree(args):
    operation, task = args.operation, args.task
    primary = Path(git("worktree", "list", "--porcelain", "-z").split("\0")[0].removeprefix("worktree ")).resolve()
    if operation == "list":
        require(not task, "Use worktree list without an ID.")
        print(git("worktree", "list"))
        return
    require(task, f"Specify a task ID for worktree {operation}.")
    target = primary.with_name(f"{primary.name}-{task}")
    branch = f"task/{task}"
    if operation == "prepare":
        require(primary == ROOT, "Prepare from the primary checkout.")
        require(not os.path.lexists(target), f"Destination exists. Verify ownership before reuse: {target}")
        require(not git("status", "--porcelain"), "Commit the intended baseline first. Local changes preserved.")
        require(git("branch", "--show-current"), "Start on a named branch.")
        git("rev-parse", "--verify", "HEAD")
        git("ls-files", "--error-unmatch", ".harness/harness.py")
        require(not any(ref.casefold() == branch.casefold() for ref in
                        git("for-each-ref", "--format=%(refname:strip=2)", "refs/heads").splitlines()),
                f"Branch already exists: {branch}")
        git("worktree", "add", "-b", branch, str(target), "HEAD")
        print(f"Prepared {target} on {branch}. Verify from the new checkout.")
    else:
        require(ROOT == target and git("branch", "--show-current") == branch,
                f"Expected {target} on {branch}")
        print(f"PASS {ROOT} on {branch} at {git('rev-parse', 'HEAD')}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("status", "Show revision, task IDs and suggested project checks."),
        ("doctor", "Report interpreter and optional Git availability."),
    ):
        commands.add_parser(name, help=help_text)
    import gates
    gates.register(commands)
    checker = commands.add_parser("check", help="Verify installation and records. Add --task to require all gates.")
    checker.add_argument("--task", type=key)
    dashboard = commands.add_parser("dashboard", help="Compare local task and worker measurements.")
    dashboard.add_argument("--project", action="append", type=Path, default=[], help="Additional project root")
    dashboard.add_argument("--json", action="store_true")
    planner = commands.add_parser("plan", help="Preview a task record or save once.")
    planner.add_argument("task", type=key)
    planner.add_argument("--brief", required=True)
    planner.add_argument("--risk", choices=STAFF, default="small")
    planner.add_argument("--focus", help="Select an installed specialist (e.g. python) or generic")
    planner.add_argument("--save", action="store_true")
    brief = commands.add_parser("context", help="Read a bounded task brief.")
    brief.add_argument("task", type=key)
    brief.add_argument("--budget", type=int, default=400, help="100-1000 words")
    brief.add_argument("--role", help="Assigned role, e.g. ph_builder or ph-builder")
    tree = commands.add_parser("worktree", help="Manage linked task checkouts.")
    tree.add_argument("operation", choices=("list", "prepare", "verify"))
    tree.add_argument("task", nargs="?", type=key)
    usage = commands.add_parser("usage", help="Record an increment of measured time.")
    usage.add_argument("task", type=key)
    usage.add_argument("--seconds", required=True, type=float)
    usage.add_argument("--usd", type=float, help="Actual measured USD for this increment")
    usage.add_argument("--tokens", type=int)
    usage.add_argument("--context-bytes", type=int)
    usage.add_argument("--rework", action="store_true", help="Mark this increment as rework")
    auto = commands.add_parser("autonomy", help="Run a bounded local objective.", allow_abbrev=False)
    auto.add_argument("operation", choices=("start", "step", "status", "pause", "resume", "stop", "events",
                                            "worker", "bundle", "analyze", "reconcile", "build-manifest", "build-verify"))
    auto.add_argument("target", help="Objective file for start, label for build commands, otherwise run ID")
    auto.add_argument("--build", help="Relative build directory")
    auto.add_argument("--digest", help="Pinned SHA-256 for build-verify")
    auto.add_argument("--allow-agent", action="store_true", help="Permit separately billed API drafts")
    auto.add_argument("--concurrency", type=int, choices=range(1, 9))
    auto.add_argument("--detach", action="store_true")
    auto.add_argument("--job")
    auto.add_argument("--attempt", type=int)
    auto.add_argument("--confirm-exit", action="store_true")
    auto.add_argument("--evidence")
    args = parser.parse_args()
    if args.action == "autonomy":
        from autonomy import cli
        return cli.run(ROOT, args)
    if args.action == "check":
        check(args.task)
    elif args.action == "gate":
        gates.run(args)
    elif args.action == "status":
        print("Revision:", revision())
        print("Tasks:", ", ".join(tasks()) or "none")
        clients, roles = profiles(read_config("manifest"))
        print("Clients:", ", ".join(clients))
        if "claude" in clients and len(clients) > 1:
            print("Claude Code role names use hyphens in place of underscores.")
        for name, role in roles.items():
            print(f"{role_name(name, clients)} | skill {name.replace('_', '-')} | "
                  f"{role['title']} | {', '.join(role['evidence'])}")
        print("Root stack and check hints (manual only):", json.dumps(read_config("project")))
    elif args.action == "doctor":
        print("Python", sys.version.split()[0], "| Git", shutil.which("git") or "unavailable (optional)")
        require(sys.version_info >= (3, 11), "Use Python 3.11+")
    elif args.action == "plan":
        plan(args)
    elif args.action == "context":
        context(args)
    elif args.action == "worktree":
        worktree(args)
    else:
        import metrics
        metrics.run(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, TypeError, KeyError, ImportError, RecursionError) as exc:
        sys.exit(f"Error: {exc}")
