"""Install the bundled setup skill for the current user, without network access."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys

NAME = "setup-project-harness"
SOURCE = Path(__file__).resolve().parent / "skills" / NAME
spec = importlib.util.spec_from_file_location("project_setup", SOURCE / "scripts/setup.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def prepare(home, client):
    dest = home.absolute() / "skills" / NAME
    setup.directory(dest)
    if dest == SOURCE or dest.is_relative_to(SOURCE):
        raise ValueError("choose a skill destination outside the source folder")
    receipt = ".installation.json"
    data = setup.read(dest / receipt)
    old = json.loads(data) if data else {}
    if not isinstance(old, dict):
        raise ValueError("unrecognized local installation receipt")
    if data is not None:
        setup.check_version(old.get("version"))
    changes, hashes = {}, {"version": setup.VERSION, "client": client}
    for path in setup.files(SOURCE):
        name = path.relative_to(SOURCE).as_posix()
        if name == receipt:
            continue
        content = setup.read(path)
        hashes[name] = setup.digest(content)
        previous = setup.read(dest / name)
        if previous is not None:
            if setup.digest(previous) == hashes[name]:
                continue
            if old.get(name) != setup.digest(previous):
                raise ValueError(f"local changes in {name}, installation skipped")
        changes[name] = previous, content
    if old.keys() - hashes.keys() or "SKILL.md" not in hashes:
        raise ValueError("different skill layout, review the installed release before replacing")
    if dest.exists():
        for extra in setup.files(dest):
            name = extra.relative_to(dest).as_posix()
            if name not in hashes and name != receipt:
                raise ValueError(f"unexpected local file {name}, installation skipped")
    if hashes != old:
        changes[receipt] = data, setup.encode(hashes)
    return dest, changes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--client", choices=("codex", "claude", "both"), default="codex",
                        help="Install a user skill for Codex, Claude Code or both")
    args = parser.parse_args()
    try:
        if sys.version_info < (3, 11):
            raise ValueError("use Python 3.11 or newer")
        homes = {"codex": Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"),
                 "claude": Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")}
        requests = list(homes) if args.client == "both" else [args.client]
        plans = [prepare(homes[key].expanduser(), key) for key in requests]
        if len({path for path, _ in plans}) != len(plans):
            raise ValueError("use separate client homes")
        for dest, changes in plans:
            if not args.preview:
                setup.apply(dest, changes)
            print("Preview" if args.preview else "Installed", dest, f"({len(changes)} changes)")
    except (ValueError, OSError, RecursionError) as exc:
        parser.exit(1, f"Install stopped: {exc}\n")
