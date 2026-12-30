"""Offline installation and in-place upgrades for a single project."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

VERSION = "1.0.0"
ASSETS = Path(__file__).resolve().parents[1] / "assets"
START = b"<!-- project-harness:begin -->"
END = b"<!-- project-harness:end -->"
MANIFEST = ".harness/manifest.json"
CONFIG = ".harness/project.json"
LIMIT = 4 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True, indent=2) + "\n").encode()


def info(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"redirected path: {path}")
    return st


def directory(path):
    for part in (*reversed(path.parents), path):
        st = info(part)
        if st and not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"directory required: {part}")


def read(path):
    directory(path.parent)
    st = info(path)
    if st is None:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > LIMIT:
        raise ValueError(f"unsafe or oversized file: {path}")
    return path.read_bytes()


def files(base):
    """Enumerate only ordinary template files. Never follow links or copy caches."""
    for item in sorted(base.iterdir()):
        if item.name in (".git", "__pycache__") or item.suffix in (".pyc", ".pyo"):
            continue
        if item.name.startswith(".env") or (item.name == "local" and base.name == ".harness"):
            continue
        st = info(item)
        if stat.S_ISDIR(st.st_mode):
            yield from files(item)
        else:
            yield item


def profile(root):
    stack, checks = [], []
    for name, kind, command in [
        ("pyproject.toml", "Python", ""), ("requirements.txt", "Python", ""),
        ("package.json", "Node.js", ""), ("Cargo.toml", "Rust", "cargo test"),
        ("go.mod", "Go", "go test ./..."), ("pom.xml", "Java", "mvn test"),
        ("build.gradle", "Gradle", ""), ("Gemfile", "Ruby", ""),
        ("CMakeLists.txt", "CMake", ""), ("project.godot", "Godot", ""),
        ("ProjectSettings/ProjectVersion.txt", "Unity", ""),
        ("composer.json", "PHP", ""), ("Package.swift", "Swift", ""),
    ]:
        if (root / name).is_file():
            if kind not in stack:
                stack.append(kind)
            if command:
                checks.append(command)
    if "Python" in stack and (root / "tests").is_dir():
        checks.append("python -m pytest" if (root / "pytest.ini").is_file()
                      else "python -m unittest discover -s tests")
    if "Node.js" in stack:
        try:
            scripts = json.loads(read(root / "package.json")).get("scripts", {})
            runner = next((cmd for lock, cmd in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"),
                           ("bun.lock", "bun")) if (root / lock).is_file()), "npm")
            if isinstance(scripts, dict):
                checks.extend(f"{runner} run {name}" for name in ("test", "lint", "build") if name in scripts)
        except (AttributeError, OSError, ValueError, RecursionError):
            pass
    if root.is_dir():
        for p in root.iterdir():
            if p.suffix.lower() in (".csproj", ".sln", ".slnx") and p.is_file():
                stack.append(".NET")
                checks.append("dotnet test")
                break
    return {"stack": stack or ["generic"], "checks": checks}


def instructions(current, old, block):
    data = current or b""
    data.decode("utf-8-sig")
    if b"\0" in data:
        raise ValueError("AGENTS.md must be UTF-8 text")
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    addition = block.replace(b"\n", newline)
    if START not in data and END not in data:
        if old:
            raise ValueError("managed section missing from AGENTS.md")
        gap = (newline if data.endswith(b"\n") else newline * 2) if data else b""
        return data + gap + addition + newline
    if data.count(START) != 1 or data.count(END) != 1 or data.index(START) >= data.index(END):
        raise ValueError("ambiguous Project Harness markers in AGENTS.md")
    a, b = data.index(START), data.index(END) + len(END)
    actual = digest(data[a:b])
    if actual == digest(block):
        return data
    if actual != old:
        raise ValueError("local edits in managed AGENTS.md block")
    return data[:a] + addition + data[b:]


def check_version(previous):
    def parse(value):
        parts = value.split(".") if isinstance(value, str) else []
        if len(parts) != 3 or any(not p.isascii() or not p.isdigit() for p in parts):
            raise ValueError("invalid installation version")
        return tuple(map(int, parts))

    if parse(previous) > parse(VERSION):
        raise ValueError("newer version installed, refresh the setup skill first")


def plan(root):
    directory(root)
    if not root.name or root == Path.home() or ".git" in {x.lower() for x in root.parts}:
        raise ValueError("choose a project directory")
    if root.is_relative_to(ASSETS.parent):
        raise ValueError("choose a target outside the setup skill")
    previous = read(root / MANIFEST)
    if previous is None and info(root / ".harness") and not (root / ".harness").is_dir():
        raise ValueError("existing .harness is not a directory")
    if previous is None and info(root / ".harness") and any((root / ".harness").iterdir()):
        raise ValueError("existing .harness directory without a manifest, no files changed")
    old = json.loads(previous) if previous is not None else {}
    if not isinstance(old, dict) or (previous is not None and (
            not isinstance(old.get("files"), dict) or not old.get("instructions_sha256"))):
        raise ValueError("invalid installation manifest")
    if previous is not None:
        check_version(old.get("version"))
    template = ASSETS / "template"
    desired = {}
    for path in files(template):
        name = path.relative_to(template).as_posix()
        if path.name == "SKILL.md.in":
            name = name.removesuffix(".in")
        if name in desired:
            raise ValueError(f"duplicate template path: {name}")
        desired[name] = read(path)
    if ".harness/harness.py" not in desired or MANIFEST in desired or CONFIG in desired:
        raise ValueError("incomplete or invalid setup skill")
    previous_files = old.get("files", {})
    hashes = {name: digest(value) for name, value in desired.items()}
    if previous_files.keys() - hashes.keys():
        raise ValueError("installed files absent in this release, review migration before continuing")
    changes = {}
    conflicts = []
    for name, value in desired.items():
        before = read(root / name)
        if before is not None:
            if digest(before) == hashes[name]:
                continue
            if previous_files.get(name) != digest(before):
                conflicts.append(name)
                continue
        changes[name] = (before, value)
    if conflicts:
        raise ValueError("existing or modified files, no writes: " + ", ".join(conflicts))
    body = read(ASSETS / "instructions.md").replace(b"\r\n", b"\n").strip()
    block = b"\n".join((START, body, END))
    current = read(root / "AGENTS.md")
    updated = instructions(current, old.get("instructions_sha256"), block)
    if updated != current:
        changes["AGENTS.md"] = (current, updated)
    cfg = read(root / CONFIG)
    defaults = profile(root)
    generated = encode(defaults)
    cfg_hash = old.get("generated_config_sha256")
    if cfg is None or digest(cfg) == cfg_hash:
        cfg_hash = digest(generated)
        if cfg is None or digest(cfg) != cfg_hash:
            changes[CONFIG] = (cfg, generated)
    else:
        custom = json.loads(cfg)
        if not isinstance(custom, dict) or any(not isinstance(custom.get(k), list)
                or not all(isinstance(s, str) for s in custom[k]) for k in ("stack", "checks")):
            raise ValueError("invalid project.json, expected stack and checks string lists")
        defaults = custom
    result = encode(dict(version=VERSION, files=hashes, instructions_sha256=digest(block),
                         generated_config_sha256=cfg_hash))
    if previous is None or digest(previous) != digest(result):
        changes[MANIFEST] = (previous, result)
    return changes, defaults


def replace(path, data, expected):
    """Prepare a complete file next to its destination and recheck before replacing."""
    if read(path) != expected:
        raise ValueError(f"file changed during setup: {path}")
    mode = path.stat().st_mode if expected is not None else None
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".ph-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if mode is not None:
            temp.chmod(stat.S_IMODE(mode))
        if read(path) != expected:
            raise ValueError(f"file changed during setup: {path}")
        if expected is None:
            # Exclusive creation avoids replacing a concurrently created file.
            if os.name == "nt":
                os.rename(temp, path)
            else:
                os.link(temp, path)
        else:
            os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def apply(root, changes):
    """Rollback only our own bytes on ordinary I/O failure."""
    created, done = [], []
    try:
        for name, (before, after) in changes.items():
            path = root / name
            directory(path.parent)
            for folder in reversed(path.parents):
                if not folder.exists():
                    folder.mkdir()
                    created.append(folder)
            replace(path, after, before)
            done.append(path)
    except BaseException:
        for path in reversed(done):
            before, after = changes[path.relative_to(root).as_posix()]
            if read(path) != after:
                continue
            if before is None:
                path.unlink()
            else:
                replace(path, before, after)
        for folder in reversed(created):
            try:
                folder.rmdir()
            except OSError:
                pass
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("target", type=Path)
    parser.add_argument("--apply", action="store_true", help="Apply the previewed installation or update")
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        parser.exit(1, "Use Python 3.11 or newer.\n")
    root = Path(os.path.abspath(args.target.expanduser()))
    try:
        changes, settings = plan(root)
        if args.apply and changes:
            apply(root, changes)
        print(json.dumps({"target": str(root), "version": VERSION,
                          "action": "unchanged" if not changes else "applied" if args.apply else "preview",
                          "changes": list(changes), "project": settings}, indent=2))
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(1, f"Setup stopped: {exc}\n")


if __name__ == "__main__":
    main()
