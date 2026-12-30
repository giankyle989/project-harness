"""Offline client contracts and end-to-end role generation in disposable checkouts."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/setup-project-harness"
SCRIPT = SKILL / "scripts/setup.py"


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target = self.base / "app"
        self.cli = self.target / ".harness/harness.py"
        self.env = dict(os.environ, CODEX_HOME=str(self.base / "codex"),
                        CLAUDE_CONFIG_DIR=str(self.base / "claude"), PYTHONUTF8="1")
        self.env.pop("PROJECT_HARNESS_API_KEY", None)

    def call(self, *args, ok=True):
        result = subprocess.run([sys.executable, "-B", *args], cwd=self.base, env=self.env,
                                capture_output=True, encoding="utf-8", timeout=40)
        self.assertEqual(result.returncode == 0, ok, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout if ok else result.stderr

    def setup(self, *args):
        return json.loads(self.call(SCRIPT, self.target, "--apply", *args))

    def put(self, name, data):
        path = self.target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_mixed_repo_both_native_formats_and_routing(self):
        self.put("apps/web/package.json", b'{"dependencies":{"react":"19"}}')
        self.put("service/pyproject.toml", b"")
        user = b"\xef\xbb\xbf# Team\r\nExisting rules.\r\n"
        existing = [self.put(p, user) for p in ("AGENTS.md", "CLAUDE.md")]
        result = self.setup("--client", "both")
        self.assertEqual(["codex", "claude"], result["project"]["clients"])
        for name in ("react", "python"):
            role = tomllib.loads((self.target / f".codex/agents/ph_{name}.toml").read_text(encoding="utf8"))
            self.assertEqual(role["name"], "ph_" + name)
            native = (self.target / f".claude/agents/ph-{name}.md").read_text(encoding="utf8")
            self.assertTrue(native.startswith(f"---\nname: ph-{name}\n"))
            self.assertIn(role["description"], native)
            for folder in (".claude", ".agents"):
                self.assertTrue((self.target / folder / f"skills/ph-{name}/SKILL.md").is_file())
        self.assertIn("tools: Read, Glob, Grep", (self.target / ".claude/agents/ph-reviewer.md").read_text())
        self.assertIn("PASS", self.call(self.cli, "check"))
        self.assertIn("ph_react", self.call(self.cli, "plan", "keyboard", "--brief", "React focus"))
        self.assertTrue(all(p.read_bytes().startswith(user) for p in existing))
        self.assertEqual([], self.setup()["changes"])
        self.assertFalse((self.target / ".claude/settings.json").exists())

    def test_claude_global_skill_and_project_with_existing_nested_rules(self):
        self.call(ROOT / "install.py", "--client", "claude")
        self.assertFalse((self.base / "codex").exists())
        script = self.base / "claude/skills/setup-project-harness/scripts/setup.py"
        self.call(script, self.target, "--profiles", "go", "--apply")
        self.assertTrue((self.target / "CLAUDE.md").is_file())
        self.assertFalse((self.target / ".codex").exists())
        self.assertFalse((self.target / "AGENTS.md").exists())
        self.assertIn("ph-go", self.call(self.cli, "plan", "mod", "--brief", "go.mod"))
        self.target = self.base / "nested"
        nested = self.put(".claude/CLAUDE.md", b"Rules")
        self.setup()
        self.assertTrue(nested.read_bytes().startswith(b"Rules"))
        self.assertFalse((self.target / "CLAUDE.md").exists())
        self.assertIn("PASS", self.call(self.target / ".harness/harness.py", "check"))

    def test_portable_focus_refresh_and_protected_role(self):
        self.setup("--client", "portable", "--profiles", "rust")
        self.assertFalse((self.target / ".codex").exists())
        self.assertFalse((self.target / ".claude").exists())
        self.assertTrue((self.target / ".harness/skills/ph-rust/SKILL.md").is_file())
        role = self.target / ".harness/agents/ph_rust.md"
        self.assertIn("PASS", self.call(self.cli, "check"))
        preview = json.loads(self.call(SCRIPT, self.target, "--profiles", "auto"))
        self.assertIn(".harness/agents/ph_rust.md", preview["retired"])
        original = role.read_bytes()
        role.write_bytes(b"local edit")
        self.assertIn(role.name, self.call(SCRIPT, self.target, "--apply", "--profiles", "auto", ok=False))
        self.assertEqual(b"local edit", role.read_bytes())
        role.write_bytes(original)
        self.setup("--profiles", "auto")
        self.assertFalse(role.exists())
        self.assertEqual([], self.setup()["changes"])
        self.assertIn("PASS", self.call(self.cli, "check"))

    def test_custom_rule_generates_procedure_and_routes_across_clients(self):
        docs = (SKILL / "references/specialties.md").read_text(encoding="utf8")
        rules = self.base / "rules.json"
        rules.write_text(docs.split("```json")[1].split("```")[0], encoding="utf8")
        self.setup("--client", "both", "--specialties", rules)
        self.assertIn("ph_local_reservation", self.call(self.cli, "plan", "seats", "--brief", "booking"))
        self.assertIn("Only one booking succeeds", (self.target /
                      ".claude/skills/ph-local-reservation/SKILL.md").read_text(encoding="utf8"))
        self.assertEqual([], self.setup()["changes"])
        rules.write_text('[{"name":"../oops"}]')
        self.call(SCRIPT, self.target, "--specialties", rules, "--apply", ok=False)
        self.assertIn("PASS", self.call(self.cli, "check"))

    def test_dual_client_conflict_blocks_all_writes(self):
        path = self.put(".claude/agents/ph-builder.md", b"local agent")
        self.call(SCRIPT, self.target, "--client", "both", "--apply", ok=False)
        self.assertEqual(b"local agent", path.read_bytes())
        self.assertFalse((self.target / ".harness").exists())
        self.assertFalse((self.target / ".codex").exists())

    def test_claude_only_pilot_and_stale_receipts(self):
        self.setup("--client", "claude", "--profiles", "react")
        self.call(self.cli, "autonomy", "start", self.target / ".harness/pilot.json")
        result = json.loads(self.call(self.cli, "autonomy", "worker", "pilot"))
        self.assertEqual("succeeded", result["status"])
        self.assertEqual(0, result["budget"]["agent_calls"])
        path = self.target / "CLAUDE.md"
        path.write_bytes(path.read_bytes() + b"\nNew project rule\n")
        self.assertEqual("blocked", json.loads(self.call(self.cli, "autonomy", "status", "pilot"))["status"])

    def test_migrate_existing_codex_record_without_resetting_config(self):
        self.setup("--client", "codex")
        path = self.target / ".harness/manifest.json"
        data = json.loads(path.read_bytes())
        old = {"version": "1.0.0", "files": data["files"], "instructions_sha256": data["instructions"]["AGENTS.md"],
               "generated_config_sha256": data["generated_config_sha256"]}
        path.write_text(json.dumps(old))
        cfg = self.put(".harness/project.json", b'{"stack":["Python"],"checks":["custom test"]}')
        before = cfg.read_bytes()
        self.setup("--client", "claude")
        self.assertEqual(["codex", "claude"], json.loads(path.read_bytes())["clients"])
        self.assertEqual(before, cfg.read_bytes())
        self.assertIn("PASS", self.call(self.cli, "check"))

    def test_past_assignment_survives_but_retired_role_cannot_dispatch(self):
        marker = self.put("package.json", b'{"dependencies":{"react":"19"}}')
        self.setup("--client", "both")
        self.call(self.cli, "plan", "focus", "--brief", "Fix keyboard focus in UI", "--save")
        self.assertIn("ph-react", self.call(self.cli, "context", "focus", "--role", "ph-react"))
        marker.unlink()
        self.setup()
        self.assertIn("ph_react", self.call(self.cli, "context", "focus"))
        self.assertIn("retired", self.call(self.cli, "context", "focus", "--role", "ph-react", ok=False))
        self.assertIn("PASS", self.call(self.cli, "check"))
