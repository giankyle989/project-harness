"""Exercise the actual harness.py entry point against disposable runs and a stand-in check."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from auto_support import HARNESS


class AutonomyCliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.script = self.root / "entry/harness.py"
        self.script.parent.mkdir()
        shutil.copyfile(HARNESS / "harness.py", self.script)
        (self.root / ".harness").mkdir()
        (self.root / ".harness/harness.py").write_text(
            "import sys\nassert sys.argv[1:] == ['check']\nprint('fixture ok')\n", encoding="utf-8")
        self.path = self.root / "approved run.json"
        self.spec = {"id": "pilot", "goal": "Review checks", "jobs": [
            {"id": "validate", "kind": "check"},
            {"id": "brief", "kind": "report", "deps": ["validate"]}]}
        self.path.write_text(json.dumps(self.spec), encoding="utf-8")

    def cli(self, *args, fails=False):
        out, err = StringIO(), StringIO()
        code = 0
        with (patch("sys.argv", [str(self.script), "autonomy", *map(str, args)]),
              redirect_stdout(out), redirect_stderr(err)):
            try:
                runpy.run_path(str(self.script), run_name="__main__")
            except SystemExit as exit:
                code = exit.code
                if isinstance(code, str):
                    print(code, file=err)
        self.assertEqual(fails, bool(code), (args, code, out.getvalue(), err.getvalue()))
        if fails and not out.getvalue():
            self.assertTrue(err.getvalue().strip())
            return err.getvalue()
        return json.loads(out.getvalue())

    def test_start_step_and_replay(self):
        start = self.cli("start", self.path)
        self.assertEqual("pilot", start["id"])
        self.assertEqual(["pending", "pending"], [j["status"] for j in start["jobs"]])
        step = self.cli("step", "pilot", "--concurrency", "2")
        self.assertEqual(1, step["attempted"])
        self.assertEqual(["succeeded", "pending"], [j["status"] for j in step["jobs"]])
        self.assertEqual("succeeded", self.cli("step", "pilot")["status"])
        self.assertEqual(0, self.cli("step", "pilot")["attempted"])
        events = self.cli("events", "pilot")
        self.assertEqual(2, len([event for event in events if event["kind"] == "claimed"]))
        self.assertNotIn("token", json.dumps(events))
        self.path.write_text(json.dumps(dict(self.spec, goal="Changed")), encoding="utf-8")
        self.assertIn("changed", self.cli("start", self.path, fails=True).lower())
        self.assertEqual([1, 1], [j["attempts"] for j in self.cli("status", "pilot")["jobs"]])

    def test_controls_preserve_attempts_and_event_order(self):
        self.cli("start", self.path)
        self.assertEqual("paused", self.cli("pause", "pilot")["status"])
        self.assertEqual(0, self.cli("step", "pilot", fails=True)["attempted"])
        self.assertEqual("active", self.cli("resume", "pilot")["status"])
        self.assertEqual("stopped", self.cli("stop", "pilot")["status"])
        self.assertEqual(0, self.cli("step", "pilot", fails=True)["attempted"])
        self.cli("resume", "pilot", fails=True)
        self.assertEqual("stopped", self.cli("status", "pilot")["status"])
        events = self.cli("events", "pilot")
        controls = ["created", "paused", "active", "stopped"]
        self.assertEqual(controls, [e["kind"] for e in events if e["kind"] in controls])
        self.assertNotIn("claimed", [e["kind"] for e in events])

    def test_strict_manifest_before_creation(self):
        spec = self.path.read_bytes()
        for invalid in (
            spec.replace(b'"kind": "check"', b'"kind":"shell","kind":"check"'),
            spec.replace(b'"goal"', b'"goal":"other","goal"'),
            spec.replace(b'"Review checks"', b'"\xff"'),
            spec.replace(b'"Review checks"', b'NaN'),
            spec.replace(b'"Review checks"', b'Infinity'),
            spec.ljust(256 * 1024 + 1),
            b"[" * 2000 + b"]" * 2000,
        ):
            with self.subTest(prefix=invalid[:100]):
                self.path.write_bytes(invalid)
                self.cli("start", self.path, fails=True)
                self.assertIn("unknown run", self.cli("status", "pilot", fails=True).lower())
        self.path.write_bytes(spec.ljust(256 * 1024))
        self.assertEqual("active", self.cli("start", self.path)["status"])

    def test_bad_step_width_never_claims(self):
        self.cli("start", self.path)
        for width in ("0", "9"):
            self.cli("step", "pilot", "--concurrency", width, fails=True)
        self.assertEqual([0, 0], [j["attempts"] for j in self.cli("status", "pilot")["jobs"]])

    def test_failed_check_holds_dependency_and_does_not_repeat(self):
        (self.root / ".harness/harness.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
        self.cli("start", self.path)
        for attempts in (1, 0):
            result = self.cli("step", "pilot", fails=True)
            self.assertEqual(attempts, result["attempted"])
            self.assertEqual("failed", result["status"])
            self.assertEqual(["failed", "pending"], [j["status"] for j in result["jobs"]])

    def test_model_job_is_blocked_without_permission(self):
        self.spec["jobs"] = [{"id": "agent", "kind": "draft", "model": "test-model", "prompt": "private draft"}]
        self.path.write_text(json.dumps(self.spec), encoding="utf-8")
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")):
            self.cli("start", self.path)
            result = self.cli("step", "pilot", fails=True)
            self.assertEqual("blocked", result["status"])
            self.assertEqual(0, result["attempted"])
            self.assertNotIn("private draft", json.dumps(result))
