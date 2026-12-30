"""Offline specialist templates. Only fixed labels and checks enter generated prose."""
from collections import deque
from itertools import islice
import json
import os
import stat
from typing import NamedTuple


class Guide(NamedTuple):
    title: str
    keywords: str
    goal: str
    trace: str
    failure: str
    control: str
    check: str


AVAILABLE = {
    "unity": Guide("Unity gameplay", "unity prefab scene monobehaviour playmode editmode",
        "Verify gameplay state and serialized references through scene changes.",
        "Trace the scene or prefab through its component and assembly definition. Keep .meta pairs intact.",
        "reload after a failed action and look for stale state", "replay a known clean start",
        "Run focused Edit Mode tests, then check the transition in Play Mode with exclusive editor access."),
    "blender": Guide("Blender assets", "blender blend mesh topology uv material bake modeling",
        "Check asset scale, silhouette and export fidelity.",
        "Identify the source collection, intended units, target camera and export preset. Work on a copy.",
        "inspect a troublesome seam or flipped normal under side lighting", "compare the original camera framing",
        "With editor access, inspect the mesh and reimport an isolated export. Compare bounds and screenshots."),
    "react": Guide("React UI", "react next.js nextjs jsx tsx frontend component hooks accessibility ui keyboard focus",
        "Preserve component state, focus and accessible interaction.",
        "Trace the route to the component, its state owner and the closest interaction test.",
        "interrupt a pending update and inspect keyboard focus", "repeat a successful interaction by keyboard",
        "Run the component suite and inspect focus order and accessible names in a browser."),
    "api": Guide("Node.js API", "api express fastify koa nestjs middleware endpoint http backend",
        "Preserve HTTP request and response contracts.",
        "Follow the route through validation, middleware and handler to the consuming client.",
        "send an invalid payload to a local fixture and check status and side effects",
        "replay a valid request and compare its response schema",
        "Run the route integration suite against isolated fixtures. Compare status, headers and body."),
    "python": Guide("Python", "python py pytest unittest pip pyproject",
        "Protect module and command interfaces across Python callers.",
        "Find the import or CLI entry point, its callers and the closest test module. Confirm the environment.",
        "pass a malformed input and inspect the exception or exit code", "repeat a valid fixture",
        "Run the focused pytest or unittest case and adjacent module tests with the project interpreter."),
    "rust": Guide("Rust", "rust cargo rustc crate rs",
        "Preserve crate boundaries and error handling.",
        "Identify the Cargo workspace member, enabled features and public call sites.",
        "exercise the error variant for an invalid value", "compare the successful round trip",
        "Check the relevant feature set with cargo test in the owning crate."),
    "dotnet": Guide(".NET", ".net dotnet c# cs csproj xunit nunit",
        "Protect .NET contracts across target frameworks.",
        "Trace the solution to the project, public type, consumer and test assembly.",
        "cancel an operation or supply invalid input and inspect the exception", "repeat a valid call",
        "Use dotnet test on the affected test project for the supported target frameworks."),
    "go": Guide("Go", "golang .go go.mod goroutine gofmt",
        "Check Go package boundaries and resource lifetimes.",
        "Trace the module to the exported function, callers and table tests.",
        "exercise an error path and check resource cleanup", "repeat a successful table row",
        "Run go test on the package and its consumers. Check for races if concurrency changed."),
    "node": Guide("Node.js", "node node.js nodejs javascript typescript npm pnpm yarn js ts",
        "Protect package entry points and asynchronous behavior.",
        "Check package.json exports, the workspace lockfile and the importing module.",
        "reject an asynchronous call and check error propagation", "import the existing public entry point",
        "Use the workspace test script and verify module resolution with its supported runtime."),
    "godot": Guide("Godot", "godot gdscript tscn",
        "Verify scene lifecycles and signal connections.",
        "Trace the scene tree, attached scripts, signals and autoloads.",
        "reload a scene and check for duplicate events", "repeat the first launch",
        "Use the project test scene and inspect the debugger after both transitions."),
    "jvm": Guide("JVM", "java kotlin gradle maven jvm",
        "Maintain JVM module compatibility.",
        "Map the Maven or Gradle module to its public class and consumer tests.",
        "exercise invalid input and inspect the exception type", "repeat a valid invocation",
        "Run the module test task using its approved Maven or Gradle setup."),
    "ruby": Guide("Ruby", "ruby rails gemfile rspec",
        "Check Ruby object behavior at caller boundaries.",
        "Trace the public method through its callers to a nearby spec or test.",
        "exercise a missing value", "repeat a valid return value assertion",
        "Use the locked bundle and run the targeted RSpec or Minitest file."),
    "cmake": Guide("CMake", "cmake ctest cpp c++",
        "Check native build targets and linkage.",
        "Trace CMakeLists.txt target declarations, public headers and consumers.",
        "build with an optional feature disabled where supported", "build the default preset",
        "Use an isolated build directory and run the affected CTest cases."),
    "php": Guide("PHP", "php composer phpunit laravel",
        "Protect PHP interfaces and autoloading.",
        "Trace the Composer namespace mapping to a service and its callers.",
        "exercise an invalid argument", "compare a valid service result",
        "Run the relevant PHPUnit suite with the project's PHP version."),
    "swift": Guide("Swift", "swift swiftpm xctest",
        "Protect Swift package interfaces.",
        "Map Package.swift products to targets, consumers and test cases.",
        "exercise the throwing or nil branch", "compare a successful call",
        "Use swift test on the package and check the affected platform if available."),
    "docs": Guide("Documentation", "docs documentation readme markdown mkdocs guide",
        "Validate instructions, examples and navigation from a reader's perspective.",
        "Trace the entry page through links to the changed example and its implementation.",
        "follow the path with a prerequisite missing", "walk an unchanged neighboring example",
        "Use the repository link checker or preview and inspect rendered anchors and code examples."),
}

MARKERS = {
    "pyproject.toml": "python", "requirements.txt": "python", "pytest.ini": "python",
    "Cargo.toml": "rust", "go.mod": "go", "pom.xml": "jvm", "build.gradle": "jvm",
    "build.gradle.kts": "jvm", "Gemfile": "ruby", "CMakeLists.txt": "cmake",
    "project.godot": "godot", "composer.json": "php", "Package.swift": "swift",
    "mkdocs.yml": "docs", "mkdocs.yaml": "docs",
}
SKIP = set("node_modules vendor dist build out target library local temp logs obj bin venv "
           "__pycache__ coverage secrets credentials private".split())
ALIASES = {"node.js": "node", ".net": "dotnet", "java": "jvm", "gradle": "jvm"}
NODE_CHECKS = [f"{runner} run {name}" for runner in ("npm", "pnpm", "yarn", "bun")
               for name in ("test", "lint", "build")]
PY_CHECKS = ["python -m pytest", "python -m unittest discover -s tests"]


def ordinary(st):
    return not (stat.S_ISLNK(st.st_mode) or
                getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def markers(root):
    """Sample whole directories in breadth-first order. Skip oversized listings."""
    try:
        for part in (*reversed(root.parents), root):
            if not ordinary(part.lstat()):
                return
    except OSError:
        return
    queue = deque([(root, 0)])
    for _ in range(64):
        if not queue:
            break
        folder, depth = queue.popleft()
        try:
            with os.scandir(folder) as entries:
                # Exclude installer outputs so a rerun near the cap sees the same inputs.
                managed = {".agents", ".codex", ".claude", ".harness", "AGENTS.md", "CLAUDE.md"}
                items = [e for e in islice(entries, 513 + len(managed)) if e.name not in managed]
            if len(items) > 512:
                continue
            for item in sorted(items, key=lambda e: e.name):
                if item.name.startswith(".") or item.name.lower() in SKIP:
                    continue
                path = folder / item.name
                st = path.lstat()
                if not ordinary(st):
                    continue
                if stat.S_ISDIR(st.st_mode) and depth < 3 and len(queue) < 64:
                    queue.append((path, depth + 1))
                elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                    yield path, depth, st.st_size
        except OSError:
            continue


def node_types(path, size):
    dependencies = set()
    if size <= 256 * 1024:
        try:
            package = json.loads(path.read_bytes())
            for name in ("dependencies", "devDependencies", "peerDependencies"):
                group = package.get(name)
                if isinstance(group, dict):
                    dependencies.update(group)
        except (OSError, ValueError, AttributeError, RecursionError):
            pass
    for key, known in (("react", ("react", "react-dom", "next")),
                       ("api", ("express", "fastify", "koa", "@nestjs/core", "hono"))):
        for name in known:
            if name in dependencies:
                yield key, name
                break


def signals(root, entries=None):
    if entries is None:
        entries = markers(root)
    for path, depth, size in entries:
        name = path.name
        parent = path.parent.name.lower()
        place = "nested " if depth else ""
        if name in MARKERS:
            yield MARKERS[name], place + name
        elif name == "package.json":
            for key, dep in list(node_types(path, size)) or [("node", "")]:
                yield key, place + name + (f" ({dep})" if dep else "")
        elif name == "ProjectVersion.txt" and parent == "projectsettings":
            yield "unity", "ProjectSettings/ProjectVersion.txt"
        elif path.suffix.lower() in (".csproj", ".sln", ".slnx"):
            yield "dotnet", place + "*" + path.suffix.lower()
        elif path.suffix.lower() == ".blend":
            yield "blender", place + "*.blend"
        elif path.match("test_*.py") and parent in ("tools", "tests"):
            yield "python", place + "test_*.py"
        elif path.suffix.lower() in (".md", ".mdx", ".rst") and parent in ("docs", "documentation"):
            yield "docs", "documentation pages"


def discover(root, config, entries=None):
    """Select up to six known specialists. Explicit profiles override detection."""
    evidence = {}
    for key, marker in signals(root, entries):
        evidence.setdefault(key, set()).add(marker)
    for label in config.get("stack", []):
        key = ALIASES.get(label.lower(), label.lower())
        if key in AVAILABLE and not (key == "node" and {"api", "react"} & evidence.keys()):
            evidence.setdefault(key, set()).add("configured stack")
    if "profiles" in config:
        keys = config["profiles"]
        if (not isinstance(keys, list) or len(keys) > 6 or
                any(not isinstance(k, str) or k not in AVAILABLE for k in keys) or
                len(set(keys)) != len(keys)):
            raise ValueError("profiles must list up to six unique names from " + ", ".join(AVAILABLE))
        for key in keys:
            evidence.setdefault(key, set()).add("configured profile")
    else:
        keys = [k for k in AVAILABLE if k in evidence][:6]

    result = []
    configured_checks = set(config.get("checks", []))
    for key in keys:
        guide = AVAILABLE[key]
        markers_found = sorted(evidence[key])
        hints = NODE_CHECKS if key in ("api", "react", "node") else PY_CHECKS if key == "python" else []
        checks = [c for c in hints if c in configured_checks]
        check = guide.check
        if checks:
            check += " Confirm applicability of " + ", ".join(f"`{c}`" for c in checks) + "."
        context = "Verify the assignment against " + ", ".join(markers_found) + "."
        agent = (f"{guide.goal} {context} {guide.trace} Work only within assigned paths. "
                 "Stop on ownership conflicts or missing prerequisites and report the gap to the lead. "
                 f"For a regression check, {guide.failure}. As a control, {guide.control}. "
                 "Report paths, observed results and outstanding risks.")
        skill = f"""# {guide.title}

1. {context} {guide.trace}
2. Define the expected outcome. For the failure case, {guide.failure}. For the unchanged control, {guide.control}.
3. Confirm local instructions, inspect scripts and obtain any required authorization before running checks. {check}
4. Repeat both cases after integration. Return evidence with the revision, steps, observed results and unverified behavior. Keep private data out of shared records.
"""
        result.append(dict(id="ph_" + key, title=guide.title, description=f"{guide.title} - {guide.goal}",
                           instructions=agent, skill=skill, keywords=guide.keywords.split(),
                           evidence=markers_found))
    return result
