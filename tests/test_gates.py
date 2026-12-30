"""Exercise gate policy, evidence and local proof replay in disposable projects."""
import argparse
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from auto_support import HARNESS
import gates


class Gates(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "project with spaces"
        self.harness = self.root / ".harness"
        self.record = self.harness / "tasks/demo.md"
        self.record.parent.mkdir(parents=True)
        self.record.write_text("# Task demo\n## Specification\nScope\n## Plan\nBuild\n"
                               "## Evidence\nMeasured\n## Handoff\nReview\n")
        self.policy = self.harness / "gates.json"
        self.receipts = self.harness / "local/gates/demo"
        self.proof = self.root / "proof/demo.log"
        self.proof.parent.mkdir()
        self.proof.write_text("PASS 42 tests\n")
        (self.root / "review.md").write_text("Control preserved")
        (self.root / "source").write_bytes(b"one\n")
        self.config = dict(owner="ph_builder", sources=["source"], stages=[
            dict(id="test", reviewer="qa", evidence=["proof/{task}.log"],
                 requires=["PASS"], forbids=["FAIL"]),
            dict(id="review", reviewer="peer", evidence=["review.md"]),
        ])
        self.save()
        self.enterContext(patch.object(gates, "ROOT", self.root))
        self.parser = argparse.ArgumentParser()
        gates.register(self.parser.add_subparsers())

    def save(self):
        self.policy.write_text(json.dumps(self.config))

    def command(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            gates.run(self.parser.parse_args(["gate", *args]))
        return output.getvalue()

    def test_aggregate_replay_budget_rejects_oversized_sources(self):
        with (self.root / "source").open("wb") as stream:
            stream.truncate(32 * 1024 * 1024)
        with self.assertRaisesRegex(ValueError, "32 MiB"):
            self.first()
        self.assertFalse(self.receipts.exists())

    def first(self):
        return self.command("pass", "demo", "test", "--reviewer", "qa")

    def last(self):
        return self.command("pass", "demo", "review", "--reviewer", "peer")

    def test_init_preview_exclusive_apply_and_default_contract(self):
        self.policy.unlink()
        args = ("init", "--owner", "dev", "--reviewer", "peer", "--source", "source", "--source", "review.md")
        preview = self.command(*args)
        self.assertEqual(json.loads(preview)["sources"], ["source", "review.md"])
        self.assertFalse(self.policy.exists())
        self.assertRaisesRegex(ValueError, "independent", self.command, *args, "--reviewer", "DEV", "--apply")
        self.assertRaisesRegex(ValueError, "Unsafe", self.command, *args, "--source", "../outside", "--apply")
        self.assertFalse(self.policy.exists())
        self.command(*args, "--apply")
        self.assertRaises(FileExistsError, self.command, *args, "--owner", "other", "--apply")
        self.assertEqual(self.policy.read_text(), preview)
        self.assertFalse((self.harness / "local").exists())
        proof = self.harness / "local/proof/demo"
        proof.mkdir(parents=True)
        first = ("pass", "demo", "test", "--reviewer", "peer")
        tests = proof / "tests.txt"
        tests.write_text("FAILURE CASE PASS")
        self.assertRaisesRegex(ValueError, "Required", self.command, *first)
        tests.write_text("FAILURE CASE PASS\nCONTROL PASS\nFAIL: one more case")
        self.assertRaisesRegex(ValueError, "Forbidden", self.command, *first)
        tests.write_text("FAILURE CASE PASSING?\nCONTROL PASS\n")
        self.assertRaisesRegex(ValueError, "Required", self.command, *first)
        tests.write_bytes(b"FAILURE CASE PASS\r\nCONTROL PASS\r\n")
        self.command(*first)
        review = proof / "review.txt"
        for text in ("APPROVED\nREJECTED", "NOT APPROVED", "UNAPPROVED", "APPROVED\nNOT APPROVED"):
            review.write_text(text)
            self.assertRaisesRegex(ValueError, "Forbidden", self.last)
        review.write_text("APPROVED?")
        self.assertRaisesRegex(ValueError, "Required", self.last)
        review.write_text("APPROVED")
        self.last()
        self.assertIn("PASS gates demo", self.command("verify", "demo"))

    def test_optional_policy_and_real_cli(self):
        for name in ("gates.py", "harness.py"):
            shutil.copy(HARNESS / name, self.harness)
        self.policy.unlink()
        gates.validate()
        self.assertEqual(gates.summary("demo"), "")
        self.assertRaisesRegex(ValueError, "Configure", gates.verify, "demo")
        self.save()
        self.assertIn("test -> review", gates.summary("demo"))

        def verify():
            return subprocess.run([sys.executable, "-B", self.harness / "harness.py", "gate", "verify", "demo"],
                                  capture_output=True, text=True)

        denied = verify()
        self.assertEqual(denied.returncode, 1)
        self.assertIn("Missing gate receipt", denied.stderr)
        self.assertFalse(self.receipts.exists())
        self.first()
        self.last()
        result = verify()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "PASS gates demo " + gates.verify("demo"))

    def test_order_identity_and_fresh_chain(self):
        self.assertIn("BLOCKED", self.command("status", "demo"))
        self.assertRaisesRegex(ValueError, "Missing gate receipt for test", self.last)
        for who in ("ph_builder", "somebody"):
            self.assertRaisesRegex(ValueError, "assigned reviewer", self.command,
                                   "pass", "demo", "test", "--reviewer", who)
        self.assertRaisesRegex(ValueError, "Unknown", self.command, "pass", "demo", "other", "--reviewer", "qa")
        self.assertFalse(self.receipts.exists())
        self.assertIn("PASS", self.first())
        self.assertRaisesRegex(ValueError, "Missing gate receipt for review", gates.verify, "demo")
        self.last()
        digest = gates.verify("demo")
        self.assertEqual(2, self.command("status", "demo").count("PASS"))
        self.assertRegex(digest, "^[0-9a-f]{64}$")
        with patch.object(gates, "ROOT", self.root / "elsewhere"):
            self.assertEqual(digest, gates.verify("demo", root=self.root))
        self.first()
        self.assertRaisesRegex(ValueError, "Stale", gates.verify, "demo")
        self.last()
        self.assertNotEqual(digest, gates.verify("demo"))

    def test_exact_task_sources_policy_evidence_and_receipt(self):
        self.first()
        self.last()
        digest = gates.verify("demo")
        for path in (self.record, self.root / "source", self.policy, self.proof, self.root / "review.md"):
            with self.subTest(path=path):
                data = path.read_bytes()
                path.write_bytes(data + b" ")
                self.assertRaisesRegex(ValueError, "Stale", gates.verify, "demo")
                if path.name != "review.md":
                    self.assertRaisesRegex(ValueError, "Stale", self.last)
                path.write_bytes(data)
                self.assertEqual(gates.verify("demo"), digest)
        receipt = self.receipts / "review.json"
        saved = json.loads(receipt.read_bytes())
        receipt.write_text(json.dumps(dict(saved, reviewer="ph_builder")))
        self.assertRaisesRegex(ValueError, "Stale", gates.verify, "demo")
        receipt.write_text("[]")
        self.assertRaisesRegex(ValueError, "Invalid receipt", gates.verify, "demo")
        receipt.unlink()
        self.assertRaisesRegex(ValueError, "Missing gate receipt", gates.verify, "demo")

    def test_missing_blank_invalid_and_disallowed_proof(self):
        self.proof.unlink()
        gates.validate()
        self.assertRaisesRegex(ValueError, "Missing gate input", self.first)
        for invalid in (b"", b"  \n", b"pass", b"PASS FAIL", b"PASS\0", b"PASS\xff", b"PASS" * 262145):
            self.proof.write_bytes(invalid)
            self.assertRaises(ValueError, self.first)
            self.assertFalse(self.receipts.exists())
        test = self.config["stages"][0]
        test["evidence"].append("control.log")
        test["requires"].append("unchanged")
        self.save()
        self.proof.write_bytes(b"PASS")
        other = self.root / "control.log"
        other.write_bytes(b"unchanged")
        self.first()
        other.write_bytes(b"unchanged FAIL")
        self.assertRaisesRegex(ValueError, "Forbidden", self.last)

    def test_strict_declarative_policy(self):
        first, last = self.config["stages"]
        for patch_fields in (dict(reviewer="PH-Builder"), dict(id="REVIEW"), dict(reviewer=None),
                             dict(evidence=[]), dict(evidence=["source"]), dict(evidence=["review.md"]),
                             dict(command="echo PASS"), dict(forbids="no"), dict(requires=[" "]),
                             dict(requires_lines=["word\nword"])):
            self.config["stages"] = [dict(first, **patch_fields), last]
            self.save()
            self.assertRaises(ValueError, gates.validate)
        self.config["stages"] = [first, last]
        for bad in ("../outside", "ab/c/../../source", r"a\file", "C:/path", ".git/config",
                    "dir./file", "con.txt", ".harness/local/gates/demo/test.json", "/absolute"):
            self.config["sources"] = [bad]
            self.save()
            self.assertRaises(ValueError, gates.validate)
        self.policy.write_text('{"owner":"one","owner":"two","sources":[],"stages":[]}')
        self.assertRaisesRegex(ValueError, "Duplicate", gates.validate)

    def test_reject_hard_links_and_redirected_storage(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        link = outside / "linked"
        link.hardlink_to(self.proof)
        self.assertRaisesRegex(ValueError, "redirected", self.first)
        link.unlink()
        local = self.harness / "local"
        try:
            local.symlink_to(outside, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            import _winapi
            _winapi.CreateJunction(str(outside), str(local))
        self.assertRaisesRegex(ValueError, "redirected", self.first)
        self.assertEqual(list(outside.iterdir()), [])
