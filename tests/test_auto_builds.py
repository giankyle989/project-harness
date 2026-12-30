"""Offline artifact identity, independent digest replay and safe paths."""
import hashlib
import json
import sys
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from auto_support import HARNESS
from autonomy.builds import manifest


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "out/release"
        self.folder.mkdir(parents=True)
        self.artifact = self.folder / "artifact.bin"
        self.artifact.write_bytes(b"content")

    def pin(self, digest=None):
        return manifest(self.root, "r1", "out/release", digest=digest)

    def test_cli_pins_and_verifies(self):
        entry = self.root / ".harness/harness.py"
        entry.parent.mkdir()
        shutil.copyfile(HARNESS / "harness.py", entry)
        shutil.copyfile(HARNESS / "gates.py", entry.parent / "gates.py")
        shutil.copytree(HARNESS / "autonomy", entry.parent / "autonomy")

        def invoke(operation, *flags):
            result = subprocess.run([sys.executable, "-B", str(entry), "autonomy", operation, "r1",
                                     "--build", "out/release", *flags], cwd=self.root,
                                    check=True, capture_output=True, timeout=15)
            return json.loads(result.stdout)

        receipt = invoke("build-manifest")
        self.assertEqual(receipt, invoke("build-verify", "--digest", receipt["digest"]))

    def test_pin_replay_then_change_and_refuse_overwrite(self):
        pinned = self.pin()
        self.assertEqual("unversioned", pinned["commit"])
        path = self.root / pinned["manifest"]
        self.assertEqual(pinned["digest"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(pinned, self.pin(pinned["digest"]))
        self.artifact.write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.pin(pinned["digest"])
        with self.assertRaisesRegex(ValueError, "differs"):
            self.pin()
        self.artifact.write_bytes(b"content")
        path.write_bytes(b"replacement")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.pin(pinned["digest"])

    def test_refuse_escape_link_and_empty(self):
        for name in ("../out", ".git", ".harness", "/etc", "", None, "out/../out"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                manifest(self.root, "r1", name)
        (self.root / "alias").hardlink_to(self.artifact)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.pin()
        self.artifact.unlink()
        with self.assertRaisesRegex(ValueError, "empty"):
            self.pin()

    @unittest.skipUnless(shutil.which("git"), "Git optional")
    def test_unborn_branch_changes_invalidate_pin(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        pinned = self.pin()
        self.assertTrue(pinned["commit"].startswith("unborn:"))
        subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/fixture-branch"], cwd=self.root, check=True)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.pin(pinned["digest"])
