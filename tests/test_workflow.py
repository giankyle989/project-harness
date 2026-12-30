"""Exercise the installed command in disposable plain folders and Git checkouts."""
import os
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


CLI = Path(".harness/harness.py")
TEMPLATE = Path(__file__).resolve().parents[1] / "skills/setup-project-harness/assets/template"


class Workflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "project with spaces"
        folder = self.root / ".harness"
        folder.mkdir(parents=True)
        for name in ("gates.py", "metrics.py"):
            shutil.copyfile(TEMPLATE / ".harness" / name, folder / name)
        script = (TEMPLATE / CLI).read_bytes().replace(b"\r\n", b"\n")
        (self.root / CLI).write_bytes(script.replace(b"\n", b"\r\n"))
        block = b"<!-- project-harness:begin -->\nRules\n<!-- project-harness:end -->"
        (self.root / "AGENTS.md").write_bytes(b"Earlier\n" + block.replace(b"\n", b"\r\n") + b"\nLater\n")
        (folder / "manifest.json").write_text(json.dumps({
            "version": "1",
            "files": {CLI.as_posix(): hashlib.sha256(script).hexdigest()},
            "instructions_sha256": hashlib.sha256(block).hexdigest(),
        }), encoding="utf-8")
        (folder / "project.json").write_text(json.dumps({
            "stack": [], "checks": ["exit 9"],
        }), encoding="utf-8")

    def cli(self, *args, root=None, ok=True):
        result = subprocess.run([sys.executable, "-B", CLI, *args], cwd=root or self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout if ok else result.stderr

    def test_plain_folder_plan_and_context(self):
        self.assertIn("Python", self.cli("doctor"))
        self.assertIn("exit 9", self.cli("status"))
        plan = ("plan", "Add-1", "--brief", "Test scope", "--risk", "broad")
        self.assertIn("ph_verifier", self.cli(*plan))
        self.assertFalse((self.root / ".harness/tasks").exists())
        self.cli(*plan, "--save")
        record = self.root / ".harness/tasks/Add-1.md"
        before = record.read_bytes()
        self.cli(*plan, "--save", ok=False)
        self.assertEqual(record.read_bytes(), before)
        text = self.cli("context", "Add-1", "--role", "ph_builder", "--budget", "100")
        self.assertLessEqual(len(text.split()), 100)
        self.assertIn("Task Add-1", text)
        self.assertIn("ph_builder", text)
        self.assertNotIn("ph_scout", text)
        self.assertIn("PASS", self.cli("check"))
        record.write_text("# Task Add-1\n## Specification\n", encoding="utf-8")
        self.assertIn("Specification", self.cli("check", ok=False))

    def profiles(self, clients=("codex",), claude_file="CLAUDE.md"):
        path = self.root / ".harness/manifest.json"
        manifest = json.loads(path.read_text())
        block = manifest.pop("instructions_sha256")
        instructions = {}
        if "codex" in clients or "portable" in clients:
            instructions["AGENTS.md"] = block
        if "claude" in clients:
            target = self.root / claude_file
            target.parent.mkdir(exist_ok=True)
            target.write_bytes((self.root / "AGENTS.md").read_bytes())
            instructions[claude_file] = block
        manifest.update(clients=clients, instructions=instructions, specialists=[
            dict(id="ph_react", title="React", description="Exercise components.", keywords=["react", "tsx"],
                 evidence=["package.json"]),
            dict(id="ph_python", title="Python", description="Check parser behavior.", keywords=["python", "py"],
                 evidence=["pyproject.toml"]),
        ])
        path.write_text(json.dumps(manifest))
        return path, manifest

    def test_plan_routes_one_builder_without_increasing_staff(self):
        self.profiles(("codex", "claude"))
        self.assertIn("ph_python", self.cli("status"))
        self.assertIn("pyproject.toml", self.cli("status"))
        plan = ("plan", "feature", "--brief", "Fix React and Python parser.py")
        preview = self.cli(*plan)
        self.assertIn("- ph_python | ph-python", preview)
        self.assertIn("- ph_reviewer", preview)
        self.assertNotIn("- ph_builder", preview)
        self.assertNotIn("- ph_react", preview)
        tied = self.cli("plan", "both", "--brief", "React React Python", "--risk", "broad")
        self.assertIn("- ph_python | ph-python", tied)
        self.assertEqual(4, tied.count("- ph_"))
        self.assertIn("- ph_builder", self.cli(*plan, "--focus", "generic"))
        self.assertIn("- ph_builder", self.cli("plan", "other", "--brief", "reactivate copies"))
        self.assertNotIn("ph_", self.cli(*plan, "--risk", "trivial"))
        isolated = self.cli(*plan, "--risk", "isolated")
        self.assertIn("ph-python", isolated)
        self.assertNotIn("- ph_python", isolated)
        self.assertIn("- ph_reviewer", isolated)
        self.cli(*plan, "--focus", "missing", "--save", ok=False)
        for focus in ("ph_react", "ph-react", "react"):
            self.assertIn("- ph_react | ph-react", self.cli(*plan, "--focus", focus))
        self.cli(*plan, "--save")
        text = self.cli("context", "feature", "--role", "ph-python", "--budget", "100")
        self.assertIn("Check parser behavior.", text)
        self.assertNotIn("ph_reviewer", text)
        self.assertLessEqual(len(text.split()), 100)
        self.cli("context", "feature", "--role", "ph_react", ok=False)

    def test_claude_uses_hyphens_and_existing_instruction_path(self):
        self.profiles(("claude",), ".claude/CLAUDE.md")
        (self.root / "AGENTS.md").unlink()
        self.cli("plan", "fix", "--brief", "Python", "--save")
        for role in ("ph_python", "ph-python"):
            text = self.cli("context", "fix", "--role", role)
            self.assertIn("- ph-python | ph-python", text)
            self.assertNotIn("ph-reviewer", text)
        self.assertIn("ph-reviewer", self.cli("context", "fix", "--role", "ph_reviewer"))
        self.assertIn("PASS", self.cli("check"))
        (self.root / ".claude/CLAUDE.md").write_text("changed")
        self.assertIn("CLAUDE.md", self.cli("check", ok=False))

    def test_corrupt_profile_or_instruction_map_fails_closed(self):
        path, manifest = self.profiles(("portable", "claude"))
        self.assertIn("PASS", self.cli("check"))
        for change in (dict(instructions={}), dict(clients=["other"]),
                       dict(instructions={"../outside": "value"}),
                       dict(specialists=[manifest["specialists"][0]] * 2),
                       dict(specialists=[dict(manifest["specialists"][0], description="one\ntwo")])):
            path.write_text(json.dumps(dict(manifest, **change)))
            self.cli("check", ok=False)

    def test_context_only_uses_one_current_plan_row(self):
        self.cli("plan", "change", "--brief", "Test", "--save")
        path = self.root / ".harness/tasks/change.md"
        path.write_text(path.read_text() + "- ph-builder | old assignment\n- ph_scout | old role\n")
        self.assertNotIn("old assignment", self.cli("context", "change", "--role", "ph_builder"))
        self.cli("context", "change", "--role", "ph_scout", ok=False)
        self.cli("context", "change", "--role", "", ok=False)
        path.write_text(path.read_text().replace("## Plan", "## Plan\n- ph-builder | duplicate"))
        self.cli("context", "change", "--role", "ph_builder", ok=False)

    def test_reject_invalid_input_and_measure_time(self):
        for bad in ("../escape", "CON", "task.name", "bad key"):
            self.cli("plan", bad, "--brief", "Test", "--save", ok=False)
        self.cli("plan", "demo", "--brief", " ", "--save", ok=False)
        self.cli("plan", "demo", "--brief", "Test", "--risk", "trivial", "--save")
        self.cli("context", "demo", "--role", "ph_reviewer", ok=False)
        self.cli("usage", "demo", "--seconds", "nan", ok=False)
        for amount in ("2", "2.5"):
            self.cli("usage", "demo", "--seconds", amount)
        self.assertIn("demo | 4.5", self.cli("dashboard"))

    def test_check_managed_block_and_files(self):
        instructions = self.root / "AGENTS.md"
        original = instructions.read_bytes()
        instructions.write_bytes(original + b"Additional rules\n")
        self.assertIn("PASS", self.cli("check"))
        instructions.write_bytes(original.replace(b"Rules", b"Changed"))
        self.assertIn("AGENTS.md", self.cli("check", ok=False))
        instructions.write_bytes(original)
        with (self.root / CLI).open("ab") as stream:
            stream.write(b"\n# modified\n")
        self.assertIn("harness.py", self.cli("check", ok=False))

    def test_hard_link_does_not_receive_metrics(self):
        self.cli("plan", "example", "--brief", "Test", "--save")
        local = self.root / ".harness/local"
        local.mkdir()
        original = self.root / "AGENTS.md"
        before = original.read_bytes()
        (local / "usage.jsonl").hardlink_to(original)
        self.cli("usage", "example", "--seconds", "2", ok=False)
        self.assertEqual(original.read_bytes(), before)

    def test_symlink_directory(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        try:
            (self.root / ".harness/tasks").symlink_to(outside, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            import _winapi
            _winapi.CreateJunction(str(outside), str(self.root / ".harness/tasks"))
        self.cli("plan", "demo", "--brief", "Test", "--save", ok=False)
        self.assertEqual(list(outside.iterdir()), [])

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_worktree_ownership_and_dirty_guard(self):
        def git(*args):
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            result = subprocess.run(["git", *args], cwd=self.root, env=env, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

        git("init", "-b", "primary")
        self.assertIn("(initial)", self.cli("status"))
        self.cli("worktree", "prepare", "demo", ok=False)
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-m", "Fixture")
        pending = self.root / "pending"
        pending.write_bytes(b"unchanged")
        self.cli("worktree", "prepare", "demo", ok=False)
        self.assertEqual(pending.read_bytes(), b"unchanged")
        pending.unlink()
        self.cli("worktree", "prepare", "demo")
        linked = self.root.with_name(self.root.name + "-demo")
        self.assertIn("task/demo", self.cli("worktree", "list"))
        self.assertIn("PASS", self.cli("worktree", "verify", "demo", root=linked))
        self.cli("worktree", "verify", "other", root=linked, ok=False)
        self.cli("worktree", "verify", "demo", ok=False)
        self.cli("worktree", "prepare", "demo", ok=False)
        self.cli("worktree", "prepare", "other", root=linked, ok=False)
