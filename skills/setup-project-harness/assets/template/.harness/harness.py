"""Offline project workflow. Requires Python 3.11+. Run from any directory."""
import argparse
import hashlib
import json
import math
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


def inside(relative):
    """Reject ambiguous paths and links, including redirected parent directories."""
    path = ROOT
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


def plan(args):
    brief = " ".join(args.brief.split())
    require(brief, "Supply a nonempty brief.")
    roles = STAFF[args.risk]
    assignments = "\n".join(f"- {role} | {ROLES[role]}" for role in roles)
    if not roles:
        assignments = "- Lead self-review for trivial work."
    record = f"""# Task {args.task}

## Specification
- Scope | {brief}
- Acceptance | Describe the observable success and exclusions.
- Failure | Reproduce the issue or identify an adverse case.
- Control | Identify behavior that must stay unchanged.

## Plan
- Starting revision | {revision()}
- Risk | {args.risk}
- Owner | Lead coordinates and integrates. Record the checkout and branch.
- Files | Assign one writer per file before editing.
- First check | Establish baseline and record the failure and control.
- Dependencies | Resolve inputs and ownership before dispatch. Review after integration.
- Expected result | Meet acceptance and preserve the control.
- Stop | Pause on conflicts, missing inputs or unsafe side effects.
{assignments}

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


def task_record(task):
    text = inside(f".harness/tasks/{key(task)}.md").read_text(encoding="utf-8-sig")
    require(text.split("\n", 1)[0] == f"# Task {task}", f"Expected # Task {task}")
    parts = re.split(r"^## (.+)$", text, flags=re.M)
    for heading in SECTIONS:
        matches = [content for name, content in zip(parts[1::2], parts[2::2]) if name == heading]
        require(len(matches) == 1 and matches[0].strip(), f"{task} needs one nonempty ## {heading}")
    return text


def context(args):
    require(100 <= args.budget <= 1000, "Choose a budget of 100-1000 words.")
    lines = task_record(args.task).splitlines()
    if "## Handoff" in lines:
        start = lines.index("## Handoff")
        lines = [lines[0], *lines[start:], *lines[1:start]]
    if args.role:
        assignments = [line for line in lines if line.startswith("- ph_")]
        chosen = [line for line in assignments if line.split()[1] == args.role]
        require(chosen, "Role has no assignment in this record.")
        lines = [lines[0], *chosen, *(line for line in lines[1:] if line not in assignments)]
    text = "\n".join(lines)
    words = list(re.finditer(r"\S+", text))
    if len(words) > args.budget:
        text = text[:words[args.budget - 1].start()] + "[truncated]"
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


def check():
    manifest = read_config("manifest")
    files = manifest.get("files")
    require(isinstance(manifest.get("version"), str) and manifest["version"]
            and isinstance(files, dict) and ".harness/harness.py" in files, "Invalid manifest")
    for name, expected in files.items():
        path = inside(name)
        require(path.is_file() and digest(path.read_bytes()) == expected, f"Missing or changed file {name}")
    data = inside("AGENTS.md").read_bytes()
    begin, end = b"<!-- project-harness:begin -->", b"<!-- project-harness:end -->"
    require(data.count(begin) == data.count(end) == 1 and data.index(begin) < data.index(end),
            "Expected exactly one intact managed block in AGENTS.md")
    block = data[data.index(begin):data.index(end) + len(end)]
    require(digest(block) == manifest.get("instructions_sha256"), "Changed instructions in AGENTS.md")
    config = read_config("project")
    for field in ("stack", "checks"):
        require(isinstance(config.get(field), list) and all(isinstance(x, str) for x in config[field]),
                f"Expected a list of strings for project.json {field}")
    records = tasks()
    for name in records:
        task_record(name)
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


def timing(args):
    path = inside(".harness/local/usage.jsonl")
    if args.action == "usage":
        task_record(args.task)
        require(math.isfinite(args.seconds) and args.seconds > 0, "Use a positive, finite duration.")
        path.parent.mkdir(exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            print(json.dumps({"task": args.task, "seconds": args.seconds}), file=stream)
        print("Recorded measured time locally.")
        return
    totals = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            task = key(entry["task"])
            totals[task] = totals.get(task, 0) + float(entry["seconds"])
    print("Task | Measured seconds")
    for task, seconds in sorted(totals.items()):
        print(f"{task} | {seconds:g}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("status", "Show revision, task IDs and suggested project checks."),
        ("check", "Verify installed files and task structure."),
        ("doctor", "Report interpreter and optional Git availability."),
        ("dashboard", "Summarize locally recorded time."),
    ):
        commands.add_parser(name, help=help_text)
    planner = commands.add_parser("plan", help="Preview a task record or save once.")
    planner.add_argument("task", type=key)
    planner.add_argument("--brief", required=True)
    planner.add_argument("--risk", choices=STAFF, default="small")
    planner.add_argument("--save", action="store_true")
    brief = commands.add_parser("context", help="Read a bounded task brief.")
    brief.add_argument("task", type=key)
    brief.add_argument("--budget", type=int, default=400, help="100-1000 words")
    brief.add_argument("--role", choices=ROLES)
    tree = commands.add_parser("worktree", help="Manage linked task checkouts.")
    tree.add_argument("operation", choices=("list", "prepare", "verify"))
    tree.add_argument("task", nargs="?", type=key)
    usage = commands.add_parser("usage", help="Record an increment of measured time.")
    usage.add_argument("task", type=key)
    usage.add_argument("--seconds", required=True, type=float)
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
        check()
    elif args.action == "status":
        print("Revision:", revision())
        print("Tasks:", ", ".join(tasks()) or "none")
        print("Project hints (manual only):", json.dumps(read_config("project")))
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
        timing(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, TypeError, KeyError, ImportError, RecursionError) as exc:
        sys.exit(f"Error: {exc}")
