"""Local delivery with a real evaluator and an offline draft adapter."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from auto_support import HARNESS

from autonomy import publish, scheduler
from autonomy.state import State, StateError


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = State(self.root)
        self.base = self.root / ".harness/local/autonomy"
        self.spec = {"id": "NUL", "goal": "Private goal", "limits": {"max_agent_calls": 1},
                     "jobs": [{"id": "CON", "kind": "draft", "model": "test-model", "prompt": "Private prompt"},
                              {"id": "con", "kind": "report", "deps": ["CON"]}]}
        self.run = scheduler.submit(self.state, self.spec)
        self.enterContext(patch.object(scheduler.resources, "capacity", return_value=(1, "")))

    def complete(self, output="Draft \u2014 one\n"):
        with patch.object(scheduler.runtime, "execute", return_value=output):
            self.assertEqual(1, scheduler.step(self.state, self.run, allow_agent=True))
        self.assertEqual(1, scheduler.step(self.state, self.run))

    def deliver(self):
        return publish.publish(self.state, self.run)

    def test_digest_provenance_report_and_replay(self):
        self.complete()
        receipt = self.deliver()
        destination = self.root / receipt["path"]
        self.assertEqual(self.base, destination.parent)
        manifest = (destination / "manifest.json").read_bytes()
        report = (destination / "report.txt").read_bytes()
        self.assertEqual(receipt["manifest_sha256"], sha256(manifest).hexdigest())
        self.assertEqual(receipt["report_sha256"], sha256(report).hexdigest())
        info = json.loads(manifest)
        self.assertEqual(receipt["report_sha256"], info["report_sha256"])
        first, last = info["jobs"]
        self.assertEqual({"CON": first["evaluation"]}, last["deps"])
        self.assertNotEqual(first["file"].casefold(), last["file"].casefold())
        output = b"".join(path.read_bytes() for path in destination.iterdir())
        self.assertNotIn(b"Private", output)
        jobs = self.state.get(self.run)["jobs"]
        for entry, job in zip(info["jobs"], jobs):
            data = (destination / entry["file"]).read_bytes()
            self.assertNotIn(job["token"].encode(), output)
            self.assertEqual(job["result"]["text"].encode(), data)
            self.assertEqual(entry["sha256"], sha256(data).hexdigest())
            self.assertEqual(entry["source"], job["result"]["manifest"]["source"])
            self.assertIn(data, report)
        self.assertEqual(report.count("Draft \u2014 one".encode()), 1)
        with patch.object(Path, "rename", side_effect=AssertionError):
            self.assertEqual(receipt, publish.publish(State(self.root), self.run))

    def test_no_partial_or_paused_delivery(self):
        with self.assertRaises(StateError):
            self.deliver()
        self.complete()
        self.state.control(self.run, "paused")
        with self.assertRaises(StateError):
            self.deliver()
        self.assertFalse(list(self.base.glob("review-*")))
        self.state.control(self.run, "active")
        self.deliver()

    def test_echoed_prompt_blocks_delivery(self):
        self.complete("Private prompt")
        with self.assertRaisesRegex(StateError, "private run data"):
            self.deliver()
        self.assertFalse(list(self.base.glob("review-*")))

    def test_changed_input_during_staging_blocks_delivery(self):
        self.complete()
        with patch.object(publish.os, "fsync",
                          side_effect=lambda _: (self.root / ".harness/tool.py").write_text("# changed")):
            with self.assertRaises(StateError):
                self.deliver()
        self.assertFalse(list(self.base.glob("review-*")))

    def test_interrupted_staging_and_concurrent_recovery(self):
        self.complete()
        with patch.object(publish.os, "fsync", side_effect=[None, OSError("disk")]):
            with self.assertRaises(StateError):
                self.deliver()
        self.assertFalse(list(self.base.glob("review-*")))
        with ThreadPoolExecutor(3) as pool:
            receipts = list(pool.map(lambda _: self.deliver(), range(3)))
        self.assertEqual([receipts[0]] * 3, receipts)
        self.assertEqual(1, len(list(self.base.glob("review-*"))))

    def test_process_loss_during_write_and_after_rename(self):
        self.complete()
        child = """
from autonomy.publish import publish
from autonomy.state import State
from pathlib import Path
import os, sys

def install(stage, destination):
    os.rename(stage, destination)
    os._exit(43)

if sys.argv[3] == 'write':
    os.fsync = lambda fd: os._exit(42)
else:
    Path.rename = install
publish(State(sys.argv[1]), sys.argv[2])
"""
        for phase, code, count in (("write", 42, 0), ("install", 43, 1)):
            result = subprocess.run([sys.executable, "-B", "-c", child, str(self.root), self.run, phase],
                                    cwd=HARNESS, timeout=15)
            self.assertEqual(code, result.returncode)
            self.assertEqual(count, len(list(self.base.glob("review-*"))))
        self.assertEqual(self.deliver(), self.deliver())

    def test_published_bytes_are_never_replaced(self):
        self.complete()
        target = self.root / self.deliver()["path"]
        for file in target.iterdir():
            good = file.read_bytes()
            changed = b"!" + good[1:]
            file.write_bytes(changed)
            with self.assertRaisesRegex(StateError, "changed"):
                self.deliver()
            self.assertEqual(changed, file.read_bytes())
            file.write_bytes(good)
        self.deliver()
        with self.state.transaction() as db:
            db.execute("DELETE FROM events WHERE kind='succeeded'")
        with self.assertRaisesRegex(StateError, "verified"):
            self.deliver()

    def test_redirect_and_hardlink_even_with_identical_contents(self):
        self.complete()
        target = self.root / self.deliver()["path"]
        outside = self.root / "outside"
        target.rename(outside)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(target))
        else:
            target.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(StateError, "unsafe"):
            self.deliver()
        if os.name == "nt":
            target.rmdir()
        else:
            target.unlink()
        outside.rename(target)
        (self.root / "alias").hardlink_to(target / "report.txt")
        with self.assertRaisesRegex(StateError, "unsafe"):
            self.deliver()
