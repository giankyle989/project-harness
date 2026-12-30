"""Black-box installation tests use only disposable projects and skills directories."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/setup-project-harness"
SETUP = SKILL / "scripts/setup.py"
CLI = ".harness/harness.py"
spec = importlib.util.spec_from_file_location("ph_setup", SETUP)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class Installation(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target = self.base / "my project"
        self.home = self.base / "codex"

    def run_py(self, *args, ok=True):
        env = dict(os.environ, CODEX_HOME=str(self.home), PYTHONUTF8="1")
        env.pop("PROJECT_HARNESS_API_KEY", None)
        result = subprocess.run([sys.executable, "-B", *args], capture_output=True,
                                encoding="utf-8", cwd=self.base, env=env, timeout=45)
        self.assertEqual(ok, result.returncode == 0, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout if ok else result.stderr

    def install(self):
        return json.loads(self.run_py(SETUP, self.target, "--apply"))

    def test_fresh_preview_global_install_and_real_offline_pilot(self):
        self.run_py(ROOT / "install.py", "--preview")
        self.assertFalse(self.home.exists())
        self.run_py(ROOT / "install.py")
        self.assertIn("0 changes", self.run_py(ROOT / "install.py"))
        installed = self.home / "skills" / SKILL.name
        self.assertEqual([installed / "SKILL.md"], list(installed.rglob("SKILL.md")))
        script = installed / "scripts/setup.py"
        preview = json.loads(self.run_py(script, self.target))
        self.assertFalse(self.target.exists())
        self.assertEqual(preview["changes"], json.loads(self.run_py(script, self.target, "--apply"))["changes"])
        self.assertTrue((self.target / ".agents/skills/ph-plan/SKILL.md").is_file())
        self.assertEqual(self.install()["action"], "unchanged")
        cli = self.target / CLI
        self.assertIn("PASS", self.run_py(cli, "check"))
        self.run_py(cli, "autonomy", "start", self.target / ".harness/pilot.json")
        result = json.loads(self.run_py(cli, "autonomy", "worker", "pilot"))
        self.assertEqual("succeeded", result["status"])
        self.assertEqual((3, 0), (result["budget"]["attempts"], result["budget"]["agent_calls"]))
        self.assertTrue((self.target / result["bundle"]["path"] / "report.txt").is_file())
        self.assertEqual(0, json.loads(self.run_py(cli, "autonomy", "step", "pilot"))["attempted"])
        (installed / "SKILL.md").write_text("local work")
        self.assertIn("local changes", self.run_py(ROOT / "install.py", ok=False))

    def test_preserves_crlf_instructions_and_does_not_run_scripts(self):
        self.target.mkdir()
        marker = self.target / "AGENTS.md"
        original = b"\xef\xbb\xbf# Team\r\nFollow local policy."
        marker.write_bytes(original)
        (self.target / "package.json").write_text(json.dumps({"scripts": {"test": "exit 14"}}))
        (self.target / "pnpm-lock.yaml").touch()
        (self.target / "source.txt").write_bytes(b"local edits")
        result = self.install()
        self.assertEqual(["pnpm run test"], result["project"]["checks"])
        self.assertTrue(marker.read_bytes().startswith(original + b"\r\n\r\n"))
        marker.write_bytes(marker.read_bytes() + b"More local guidance.\r\n")
        self.assertEqual(self.install()["changes"], [])
        self.assertEqual(1, marker.read_bytes().count(setup.START))
        self.assertEqual(b"local edits", (self.target / "source.txt").read_bytes())
        marker.write_bytes(marker.read_bytes().replace(b"## Project Harness", b"## Changed"))
        self.assertIn("local edits", self.run_py(SETUP, self.target, "--apply", ok=False))

    def test_modified_file_or_preexisting_role_is_a_conflict(self):
        role = self.target / ".codex/agents/ph_builder.toml"
        role.parent.mkdir(parents=True)
        role.write_text("custom")
        self.assertIn(role.name, self.run_py(SETUP, self.target, "--apply", ok=False))
        self.assertFalse((self.target / ".harness").exists())
        self.assertEqual("custom", role.read_text())
        role.unlink()
        self.install()
        role.write_text("edited")
        self.assertIn(role.name, self.run_py(SETUP, self.target, "--apply", ok=False))
        self.assertEqual("edited", role.read_text())

    def test_upgrades_only_unchanged_files_and_preserves_configuration(self):
        self.install()
        profile = self.target / ".harness/project.json"
        (self.target / "Cargo.toml").touch()
        self.assertIn("Rust", self.install()["project"]["stack"])
        profile.write_text('{"stack":["custom"],"checks":["team test"]}')
        source = self.base / "release"
        shutil.copytree(SKILL, source)
        with (source / "assets/template" / CLI).open("ab") as stream:
            stream.write(b"\n# new version\n")
        result = json.loads(self.run_py(source / "scripts/setup.py", self.target, "--apply"))
        self.assertIn(CLI, result["changes"])
        self.assertEqual(["custom"], json.loads(profile.read_bytes())["stack"])
        self.assertIn("PASS", self.run_py(self.target / CLI, "check"))

    def test_rollback_preserves_existing_instructions(self):
        self.target.mkdir()
        marker = self.target / "AGENTS.md"
        marker.write_bytes(b"original")
        changes, _ = setup.plan(self.target)
        real = setup.replace

        def fail(path, data, before):
            if path.name == "manifest.json":
                raise OSError("simulated disk error")
            real(path, data, before)

        with patch.object(setup, "replace", fail), self.assertRaises(OSError):
            setup.apply(self.target, changes)
        self.assertEqual([marker], list(self.target.iterdir()))
        self.assertEqual(b"original", marker.read_bytes())

    def test_older_installer_refuses_to_downgrade(self):
        self.install()
        manifest = self.target / ".harness/manifest.json"
        data = json.loads(manifest.read_bytes())
        data["version"] = "100.0.0"
        manifest.write_text(json.dumps(data))
        self.assertIn("newer version", self.run_py(SETUP, self.target, "--apply", ok=False))
        self.assertEqual(data, json.loads(manifest.read_bytes()))

    def test_late_change_is_not_overwritten(self):
        self.target.mkdir()
        changes, _ = setup.plan(self.target)
        marker = self.target / "AGENTS.md"
        marker.write_text("concurrent edit")
        with self.assertRaises(ValueError):
            setup.apply(self.target, changes)
        self.assertEqual("concurrent edit", marker.read_text())
        self.assertFalse((self.target / ".harness").exists())

    def test_redirected_target_parent_refused(self):
        self.target.mkdir()
        external = self.base / "unrelated"
        external.mkdir()
        link = self.target / ".agents"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(external), str(link))
        else:
            link.symlink_to(external, target_is_directory=True)
        self.assertIn("redirected", self.run_py(SETUP, self.target, "--apply", ok=False))
        self.assertEqual([], list(external.iterdir()))
        self.assertFalse((self.target / ".harness").exists())
