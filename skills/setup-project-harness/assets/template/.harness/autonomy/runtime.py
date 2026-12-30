"""Bounded text adapters for approved local jobs. No caller-supplied commands."""
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import sys
from threading import Thread
from time import monotonic

from . import draft
from .state import _name


MAX_BYTES = 64 * 1024
MAX_PROMPT = 8192
_FIELDS = {"id", "kind", "deps", "resources", "requires", "forbids"}
_EXTRA = {
    "context": {"task", "role", "budget"}, "gate": {"task"}, "check": set(), "report": set(),
    "draft": {"model", "prompt", "provider", "max_output_tokens", "max_context_bytes"},
}


def _limit(job, name, low, high):
    value = job.get(name, high)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low} to {high}")


def _text(value, limit=MAX_BYTES):
    if (not isinstance(value, str) or not value.strip() or "\0" in value
            or len(value.encode("utf-8")) > limit):
        raise ValueError(f"expected nonempty text up to {limit} bytes")
    return value


def validate_job(job):
    """Check adapter fields. The scheduler validates the shared graph fields."""
    kind = job.get("kind") if isinstance(job, dict) else None
    if not isinstance(kind, str) or kind not in _EXTRA:
        raise ValueError("unknown job kind")
    if job.keys() - _FIELDS - _EXTRA[kind]:
        raise ValueError(f"unexpected {kind} job field")
    if kind in ("context", "gate"):
        key = _name(job.get("task"))
        if re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[0-9]", key, re.I):
            raise ValueError("reserved task name")
        if kind == "context":
            _limit(job, "budget", 100, 1000)
            if "role" in job and (not isinstance(job["role"], str)
                                  or not re.fullmatch(r"ph[_-][a-z][a-z0-9_-]{0,48}", job["role"])):
                raise ValueError("invalid context role")
    elif kind == "draft":
        provider = job.get("provider", "openai")
        if not isinstance(provider, str) or provider not in draft.KEYS:
            raise ValueError("invalid draft provider")
        _limit(job, "max_output_tokens", 1, draft.MAX_OUTPUT_TOKENS)
        _limit(job, "max_context_bytes", 1, MAX_BYTES)
        model = _text(job.get("model"), 128)
        if not re.fullmatch(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*", model):
            raise ValueError("invalid draft model")
        _text(job.get("prompt"), MAX_PROMPT)
    elif kind == "report" and not job.get("deps"):
        raise ValueError("report needs dependencies")


def _exchange(results, stream, data=None):
    # Separate pipes prevent a full stderr or a child ignoring stdin blocking
    # the caller past its deadline. Each reader retains at most one extra byte.
    try:
        with stream:
            if data is None:
                output = stream.read(MAX_BYTES + 1)
            else:
                stream.write(data)
                output = b""
        results.put((stream, output))
    except OSError as exc:
        results.put((stream, exc))


def _run(root, args, timeout, control=None):
    deadline = monotonic() + timeout
    env = os.environ.copy()
    keys = {name: env.pop(name, "") for name in draft.KEYS.values()}
    prompt = None
    if control:
        name = draft.KEYS[control.get("provider", "openai")]
        key = keys[name]
        if not key or not key.isascii() or not key.isprintable() or " " in key:
            raise ValueError(f"draft requires {name}")
        if any(secret and (secret in control["input"] or secret in control["model"])
               for secret in keys.values()):
            raise ValueError("draft input contains a credential")
        prompt = json.dumps(control).encode("utf-8")
        env = {name: key}
        if os.name == "nt":
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    try:
        child = subprocess.Popen(args, cwd=root, shell=False, env=env, stdout=subprocess.PIPE,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                 stderr=subprocess.PIPE, stdin=subprocess.PIPE if prompt else subprocess.DEVNULL)
    except OSError as exc:
        raise RuntimeError(f"could not launch adapter: {exc}") from exc

    results = Queue()
    streams = [(child.stdout, None), (child.stderr, None)]
    if prompt:
        streams.append((child.stdin, prompt))
    captured = {}
    try:
        for stream, data in streams:
            Thread(target=_exchange, args=(results, stream, data), daemon=True).start()
        for _ in streams:
            stream, output = results.get(timeout=max(0, deadline - monotonic()))
            if isinstance(output, OSError):
                raise TimeoutError("adapter pipe interrupted") from output
            if len(output) > MAX_BYTES:
                raise TimeoutError("adapter interrupted at output limit")
            captured[stream] = output
        code = child.wait(timeout=max(0, deadline - monotonic()))
    except (Empty, subprocess.TimeoutExpired, OSError, RuntimeError) as exc:
        # Killing the direct process cannot prove all descendants stopped.
        try:
            child.kill()
            child.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        reason = "adapter timed out" if isinstance(exc, (Empty, subprocess.TimeoutExpired)) else "adapter interrupted"
        if isinstance(exc, TimeoutError):
            reason = str(exc)
        raise TimeoutError(f"{reason}, reconcile before retry") from exc

    if code:
        if prompt:
            raise TimeoutError("draft interrupted, reconcile before retry")
        message = (captured[child.stderr] or captured[child.stdout])[:512]
        raise RuntimeError(f"adapter exited {code}: {message.decode('utf-8', 'replace').strip()}")
    try:
        text = _text(captured[child.stdout].decode("utf-8")).replace("\r\n", "\n")
    except ValueError as exc:
        if prompt:
            raise TimeoutError("invalid draft response, reconcile before retry") from None
        raise RuntimeError("invalid or empty adapter output") from exc
    if control:
        if any(secret and secret in text for secret in keys.values()):
            raise TimeoutError("invalid draft response, reconcile before retry")
        metadata = captured[child.stderr]
        counts = {}
        if metadata.startswith(b"usage "):
            try:
                counts = json.loads(metadata[6:])
            except (ValueError, RecursionError):
                pass
        return draft.DraftText(text, control, counts if isinstance(counts, dict) else {})
    return text


def execute(root, job, inputs, *, timeout, allow_agent=False):
    """Return UTF-8 text or raise TimeoutError for an uncertain interruption."""
    validate_job(job)
    if type(timeout) not in (float, int) or not 0 < timeout <= 3600:
        raise ValueError("invalid adapter timeout")
    deps = job.get("deps", [])
    if set(deps) != set(inputs):
        raise ValueError("dependency inputs do not match job")
    kind = job["kind"]
    root = Path(root).resolve(strict=True)
    if kind in ("check", "context", "gate"):
        args = [sys.executable, "-B", "-X", "utf8", str(root / ".harness/harness.py"), kind]
        if kind == "context":
            args.extend(["--budget", str(job.get("budget", 400))])
            if "role" in job:
                args.extend(["--role", job["role"]])
            args.append(job["task"])
        elif kind == "gate":
            args.extend(["verify", job["task"]])
        return _run(root, args, timeout)

    sections = []
    remaining = MAX_BYTES
    for key in deps:
        section = _text(f"## {key}\n{_text(inputs[key])}\n", remaining)
        remaining -= len(section.encode("utf-8"))
        sections.append(section)
    if kind == "report":
        return "".join(sections)

    if allow_agent is not True:
        raise ValueError("draft requires explicit agent authorization")
    args = [sys.executable, "-I", "-B", str(Path(__file__).with_name("draft.py"))]
    prompt = job["prompt"] + "\n\nDependency text\n" + "".join(sections)
    control = {name: job[name] for name in ("model", "provider", "max_output_tokens") if name in job}
    control.update(input=_text(prompt, job.get("max_context_bytes", MAX_BYTES)), timeout=timeout)
    return _run(root, args, timeout, control)
