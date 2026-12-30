"""Pin and verify a nonempty artifact directory offline. This never executes artifacts."""
import hashlib
import json
from pathlib import Path
import re
import stat

from .evaluation import _inspect, _revision
from .state import _link, _name, _storage


def _check(path, *, directory=False):
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not valid or _link(info):
        raise ValueError(f"unsafe build evidence path: {path}")
    return info.st_size


def _files(folder):
    _check(folder, directory=True)
    for item in sorted(folder.iterdir(), key=lambda p: p.name):
        if stat.S_ISDIR(item.lstat().st_mode):
            yield from _files(item)
        else:
            _check(item)
            with item.open("rb") as source:
                yield item, hashlib.file_digest(source, "sha256").hexdigest()


def manifest(root, revision, build, *, digest=None):
    """Replay a reviewed file inventory against a separately kept SHA-256 digest."""
    root = Path(root).absolute()
    _name(revision)
    if not build or build.split("/")[0].casefold() == ".harness":
        raise ValueError("use --build with a project-relative artifact directory")
    if digest is not None and not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("expected a SHA-256 digest")
    _check(root, directory=True)
    if _inspect(root, build) is None:
        raise ValueError("artifact directory missing")
    folder = root / build
    commit = _revision(root)
    files = {p.relative_to(folder).as_posix(): sha for p, sha in _files(folder)}
    if not files:
        raise ValueError("empty artifact directory")
    if commit != _revision(root):
        raise ValueError("source changed while hashing")
    record = dict(version=1, revision=revision, commit=commit, build=build, files=files)
    data = json.dumps(record, sort_keys=True, indent=2).encode()
    actual = hashlib.sha256(data).hexdigest()
    if digest is not None and actual != digest:
        raise ValueError("artifacts or revision changed since review")
    path = _storage(root).with_name(f"build-{revision}.json")
    if digest is None:
        try:
            with path.open("xb") as out:
                out.write(data)
        except FileExistsError:
            pass
    if _check(path) != len(data) or path.read_bytes() != data:
        raise ValueError("manifest differs, use a new revision for changes")
    return dict(manifest=path.relative_to(root).as_posix(), digest=actual, revision=revision,
                commit=commit, build=build, file_count=len(files))
