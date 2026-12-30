"""Exercise acceptance and replay independently of the adapter, with disposable runs."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import auto_support  # noqa: F401 - load the template package

from autonomy import evaluation, scheduler
from autonomy.state import State, StateError


GOOD = "PASS\nverified \u2014 full\n"


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root / ".harness/harness.py"
        self.source.parent.mkdir()
        self.source.write_bytes(b"# original\n")
        self.enterContext(patch("autonomy.resources.capacity", side_effect=lambda root, n, caps: (n, "")))
        self.state = State(self.root)
        self.check = {"id": "probe", "kind": "check", "requires": ["PASS", "verified"],
                      "forbids": ["ERROR", "BLOCKED"]}
        self.other = {"id": "other", "kind": "check"}
        self.report = {"id": "report", "kind": "report", "deps": ["probe"]}
        self.spec = {"id": "pilot", "goal": "Verify evidence", "jobs": [
            self.check, self.other, self.report]}
        self.execute = self.enterContext(patch.object(scheduler.runtime, "execute", return_value=GOOD))

    def start(self):
        scheduler.submit(self.state, self.spec)
        self.assertEqual(2, scheduler.step(self.state, "pilot", concurrency=2))
        self.assertEqual("active", scheduler.summary(self.state, "pilot")["status"])

    def complete(self):
        self.start()
        self.assertEqual(1, scheduler.step(self.state, "pilot"))
        self.assertEqual({"probe": GOOD}, self.execute.call_args.args[2])
        self.assertEqual("succeeded", scheduler.summary(self.state, "pilot")["status"])

    def replace_result(self, job, value):
        with self.state.transaction() as db:
            db.execute("UPDATE jobs SET result=? WHERE run='pilot' AND id=?", (json.dumps(value), job))

    def replay(self, expected, statuses):
        self.state.control("pilot", "paused")
        reopened = State(self.root)
        reopened.control("pilot", "active")
        self.execute.reset_mock()
        for _ in range(2):
            summary = scheduler.summary(reopened, "pilot")
            self.assertEqual(expected, summary["status"])
            self.assertEqual(statuses, [j["status"] for j in summary["jobs"]])
            if expected == "blocked":
                self.assertIn("stale", summary["reason"])
            self.assertEqual(0, scheduler.step(reopened, "pilot"))
        self.execute.assert_not_called()

    def test_adapter_return_alone_cannot_pass(self):
        for i, text in enumerate(("PASS", GOOD + "BLOCKED", " ", None, GOOD + "\0", GOOD + "x" * 65536)):
            with self.subTest(case=i):
                run = scheduler.submit(self.state, dict(self.spec, id=f"invalid{i}",
                                                        jobs=[self.check, self.report]))
                self.execute.return_value = text
                self.assertEqual(1, scheduler.step(self.state, run))
                self.assertEqual(0, scheduler.step(self.state, run))
                result = scheduler.summary(State(self.root), run)
                self.assertEqual("failed", result["status"])
                self.assertEqual(["failed", "pending"], [j["status"] for j in result["jobs"]])
                self.assertEqual([1, 0], [j["attempts"] for j in result["jobs"]])

    def test_unchanged_replay_binds_exact_text_and_attempt(self):
        self.complete()
        probe, _, report = self.state.get("pilot")["jobs"]
        manifest = probe["result"]["manifest"]
        self.assertEqual(hashlib.sha256(GOOD.encode()).hexdigest(), manifest["output"])
        self.assertEqual(probe["token"], manifest["token"])
        self.assertEqual(1, manifest["attempt"])
        self.assertEqual({"probe"}, set(report["result"]["manifest"]["deps"]))
        scheduler.submit(State(self.root), self.spec)
        self.replay("succeeded", ["succeeded"] * 3)

    def test_whitespace_swap_prevents_downstream_dispatch(self):
        self.start()
        result = self.state.get("pilot")["jobs"][0]["result"]
        self.replace_result("probe", dict(result, text=GOOD.rstrip()))
        self.replay("blocked", ["blocked", "succeeded", "pending"])

    def test_legacy_success_without_manifest_is_unverified(self):
        self.start()
        self.replace_result("probe", {"text": GOOD})
        self.replay("blocked", ["blocked", "succeeded", "pending"])

    def test_replaced_output_and_matching_digest_invalidate_completed_descendants(self):
        self.complete()
        result = self.state.get("pilot")["jobs"][0]["result"]
        result["text"] += " amended"
        result["manifest"]["output"] = hashlib.sha256(result["text"].encode()).hexdigest()
        self.replace_result("probe", result)
        self.replay("blocked", ["blocked", "succeeded", "blocked"])

    def test_wrong_dependency_digest_invalidates_only_report(self):
        self.complete()
        result = self.state.get("pilot")["jobs"][2]["result"]
        result["manifest"]["deps"]["probe"] = "0" * 64
        self.replace_result("report", result)
        self.replay("blocked", ["succeeded", "succeeded", "blocked"])

    def test_changed_claim_token(self):
        self.complete()
        with self.state.transaction() as db:
            db.execute("UPDATE jobs SET token=? WHERE id='probe'", ("0" * 32,))
        self.replay("blocked", ["blocked", "succeeded", "blocked"])

    def test_boolean_is_not_the_accepted_attempt_number(self):
        self.complete()
        result = self.state.get("pilot")["jobs"][0]["result"]
        result["manifest"]["attempt"] = True
        self.replace_result("probe", result)
        self.replay("blocked", ["blocked", "succeeded", "blocked"])

    def test_missing_success_receipt(self):
        self.complete()
        with self.state.transaction() as db:
            db.execute("DELETE FROM events WHERE job='probe' AND kind='succeeded'")
        self.replay("blocked", ["blocked", "succeeded", "blocked"])

    def test_changed_attempt_count(self):
        self.complete()
        with self.state.transaction() as db:
            db.execute("UPDATE jobs SET attempts=attempts+1 WHERE id='probe'")
        self.replay("blocked", ["blocked", "succeeded", "blocked"])

    def test_objective_change_even_when_job_rows_still_match(self):
        self.complete()
        with self.state.transaction() as db:
            db.execute("UPDATE runs SET objective=?", (json.dumps(dict(self.spec, goal="New goal")),))
        self.replay("blocked", ["blocked"] * 3)

    def test_changed_rules_in_both_snapshots_cannot_override_approval(self):
        scheduler.submit(self.state, self.spec)
        self.check["requires"] = []
        with self.state.transaction() as db:
            db.execute("UPDATE runs SET objective=?", (json.dumps(self.spec),))
            db.execute("UPDATE jobs SET spec=? WHERE id='probe'", (json.dumps(self.check),))
        self.replay("blocked", ["pending"] * 3)

    def test_changed_managed_file_or_task_invalidates_check(self):
        task = self.root / ".harness/tasks/note.md"
        managed = self.root / ".agents/skills/sample/SKILL.md"
        managed.parent.mkdir(parents=True)
        task.parent.mkdir(parents=True)
        manifest = self.root / ".harness/manifest.json"
        manifest.write_text(json.dumps({"files": {".agents/skills/sample/SKILL.md": "sample"}}))
        managed.write_text("instructions")
        self.complete()
        task.write_text("a new task")
        self.replay("blocked", ["blocked"] * 3)
        task.unlink()
        self.replay("succeeded", ["succeeded"] * 3)
        managed.write_text("changed")
        self.replay("blocked", ["blocked"] * 3)

    def test_claude_instruction_change_invalidates_check_and_report(self):
        self.complete()
        for name in ("CLAUDE.md", ".claude/CLAUDE.md"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("new instructions")
            self.replay("blocked", ["blocked"] * 3)
            path.unlink()
            self.replay("succeeded", ["succeeded"] * 3)

    def test_context_reads_only_requested_task_and_code(self):
        task = self.root / ".harness/tasks/note.md"
        task.parent.mkdir(parents=True)
        task.write_text("first")
        objective = {"jobs": [{"kind": "context", "task": "note"}]}
        original = evaluation.approval(self.root, objective)
        task.with_name("other.md").write_text("other")
        self.assertEqual(original, evaluation.approval(self.root, objective))
        task.write_text("second")
        self.assertNotEqual(original, evaluation.approval(self.root, objective))

    def test_check_refuses_escaping_manifest_and_oversized_input(self):
        manifest = self.root / ".harness/manifest.json"
        manifest.write_text(json.dumps({"files": {"../external": "invalid"}}))
        with self.assertRaisesRegex(StateError, "unsafe source"):
            scheduler.submit(self.state, self.spec)
        with manifest.open("wb") as output:
            output.truncate(32 * 1024 * 1024)
        with self.assertRaisesRegex(StateError, "oversized source"):
            evaluation.approval(self.root, self.spec)

    def test_source_change_before_first_dispatch(self):
        scheduler.submit(self.state, self.spec)
        self.source.write_bytes(b"# modified\n")
        self.replay("blocked", ["pending"] * 3)

    def test_source_change_after_success(self):
        self.complete()
        self.source.write_bytes(b"# modified\n")
        self.replay("blocked", ["blocked"] * 3)

    def test_source_change_during_execution(self):
        def drift(*args, **kwargs):
            self.source.write_bytes(b"# modified\n")
            return GOOD

        self.execute.side_effect = drift
        scheduler.submit(self.state, self.spec)
        self.assertEqual(1, scheduler.step(self.state, "pilot"))
        self.assertEqual("blocked", self.state.get("pilot")["jobs"][0]["status"])
        self.replay("blocked", ["blocked", "pending", "pending"])
