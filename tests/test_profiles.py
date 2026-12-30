"""Offline specialist discovery in disposable workspaces."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "skills/setup-project-harness/scripts/profiles.py"
spec = importlib.util.spec_from_file_location("profiles", SCRIPT)
profiles = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profiles)


class Discovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def add(self, name, body=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def roles(self, **config):
        return {p["id"]: p for p in profiles.discover(self.root, config)}

    def test_node_specialties_use_dependency_keys_only(self):
        self.add("apps/private-name/package.json", json.dumps({
            "scripts": {"test": "dangerous-command", "build": "react"},
            "dependencies": {"react": "private-version", "express": "*"}}))
        roles = self.roles(stack=["Node.js"], checks=["dangerous-command"])
        self.assertEqual(set(roles), {"ph_react", "ph_api"})
        for value in ("private-name", "private-version", "dangerous-command"):
            self.assertNotIn(value, str(roles))
        self.assertIn("keyboard", roles["ph_react"]["skill"])
        self.assertIn("status", roles["ph_api"]["skill"])

    def test_generic_node_and_python(self):
        self.add("package.json", '{"scripts":{"test":"react"}}')
        self.add("pyproject.toml")
        roles = self.roles(checks=["python -m pytest", "pnpm run test"])
        self.assertEqual(set(roles), {"ph_python", "ph_node"})
        self.assertIn("pnpm run test", roles["ph_node"]["skill"])
        self.assertIn("python -m pytest", roles["ph_python"]["skill"])
        for body in ("[", '{"dependencies": [ "react" ]}', "[" * 2048,
                     '{"dependencies":{"react":"' + "x" * 300000 + '"}}'):
            self.add("package.json", body)
            self.assertIn("ph_node", self.roles())

    def test_project_markers_and_controls(self):
        for name in ("Game/ProjectSettings/ProjectVersion.txt", "tools/Service.csproj",
                     "libs/socket/go.mod", "Cargo.toml", "docs/setup.md"):
            self.add(name)
        roles = self.roles()
        self.assertEqual(set(roles), {"ph_unity", "ph_dotnet", "ph_go", "ph_rust", "ph_docs"})
        self.assertIn("Edit Mode", roles["ph_unity"]["skill"])
        for role in roles.values():
            self.assertTrue(role["evidence"] and role["keywords"])
            for word in ("failure", "control", "evidence"):
                self.assertIn(word, role["skill"].lower())

    def test_scratch_and_explicit_selection(self):
        self.assertEqual({}, self.roles(stack=["generic"]))
        self.assertEqual({"ph_python"}, set(self.roles(stack=["Python"])))
        self.add("Cargo.toml")
        self.assertEqual({}, self.roles(profiles=[]))
        self.assertEqual({"ph_docs"}, set(self.roles(profiles=["docs"])))
        for value in ("docs", [None], ["unknown"], ["docs"] * 7):
            with self.assertRaises(ValueError):
                self.roles(profiles=value)

    def test_bounded_stable_result(self):
        for name in ("Cargo.toml", "go.mod", "x.sln", "pom.xml", "Gemfile",
                     "CMakeLists.txt", "Package.swift", "composer.json"):
            self.add(name)
        first = profiles.discover(self.root, {})
        self.assertEqual(6, len(first))
        self.assertEqual(first, profiles.discover(self.root, {}))

    def test_skips_private_generated_deep_and_redirected_paths(self):
        for path in (".env.local", ".harness", "Local", "Library", "node_modules", "a/b/c/d"):
            self.add(path + "/go.mod")
        outside = self.root / ".private"
        source = self.add(".private/package.json", '{"dependencies":{"react":"*"}}')
        os.link(source, self.root / "package.json")
        link = self.root / "nested"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        else:
            link.symlink_to(outside, target_is_directory=True)
        self.assertEqual({}, self.roles())

    def test_game_project_and_tooling(self):
        self.add("Game/ProjectSettings/ProjectVersion.txt")
        self.add("art/blender/props/ship.blend")
        self.add("tools/test_parse.py")
        self.add("docs/overview.md")
        self.assertEqual(set(self.roles()), {"ph_unity", "ph_blender", "ph_python", "ph_docs"})

    def test_listing_limit_is_stable_after_installation(self):
        self.add("tools/go.mod")
        for i in range(511):
            self.add(f"tools/{i}")
        self.assertIn("ph_go", self.roles())
        self.add("tools/AGENTS.md")
        self.assertIn("ph_go", self.roles())
        self.add("tools/extra")
        self.assertEqual({}, self.roles())
