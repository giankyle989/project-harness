"""Local receipts, fixed-duration projections and refusal to replay unverified work."""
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

from autonomy import learning, scheduler
from autonomy.state import State


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.entry = self.root / ".harness/harness.py"
        self.entry.parent.mkdir()
        shutil.copyfile(HARNESS / "harness.py", self.entry)
        self.now = 100
        self.state = State(self.root, clock=lambda: self.now)
        self.execute = self.enterContext(patch.object(scheduler.runtime, "execute"))
        self.enterContext(patch.object(scheduler.resources, "capacity", return_value=(1, "")))
        self.job = {"id": "a", "kind": "check", "requires": ["PRIVATE"]}

    def submit(self, run="run", jobs=None):
        scheduler.submit(self.state, {"id": run, "goal": "PRIVATE", "jobs": jobs or [self.job],
                                     "limits": {"concurrency": 3, "max_agent_calls": 2}})

    def step(self, seconds, output="PRIVATE", run="run", agent=False):
        def execute(*args, **kwargs):
            self.now += seconds
            if isinstance(output, Exception):
                raise output
            return output
        self.execute.side_effect = execute
        self.assertEqual(1, scheduler.step(self.state, run, allow_agent=agent))

    def cli(self, status):
        env = dict(os.environ, PYTHONPATH=str(HARNESS))
        result = subprocess.run([sys.executable, "-B", str(self.entry), "autonomy", "analyze", "run"],
                                cwd=self.root, env=env, capture_output=True, timeout=20)
        self.assertEqual(status, result.returncode, result.stderr)
        self.assertNotIn(b"PRIVATE", result.stdout)
        return json.loads(result.stdout)

    def test_ordered_batches_honor_dependencies_resource_case_and_width_cap(self):
        self.submit(jobs=[dict(self.job, resources=["Desk"]), dict(self.job, id="b", resources=["desk"]),
                          dict(self.job, id="c"), {"id": "d", "kind": "report", "deps": ["a", "b", "c"]}])
        for seconds in (5, 4, 3, 2):
            self.step(seconds)
        before = self.state.events("run")
        result = self.cli(0)
        self.assertEqual(14, result["measured"]["elapsed_seconds"])
        self.assertEqual(0, result["measured"]["reserved_agent_calls"])
        self.assertEqual(0, result["measured"]["agent_calls"])
        self.assertEqual([(1, 4, 14), (2, 3, 11), (3, 3, 11)],
                         [(p["width"], p["batches"], p["seconds"]) for p in result["projections"]])
        self.assertEqual(before, self.state.events("run"))
        self.entry.with_name("changed.py").write_bytes(b"# changed")
        stale = self.cli(1)
        self.assertFalse(stale["projections"])
        self.assertIn("stale", stale["reason"])

    def test_changed_acceptance_rule_fails_even_if_current_text_passes(self):
        self.submit()
        self.step(1)
        with self.state.transaction() as db:
            objective = json.loads(db.execute("SELECT objective FROM runs").fetchone()[0])
            objective["jobs"][0]["requires"] = ["PR"]
            db.execute("UPDATE runs SET objective=?", (json.dumps(objective),))
            db.execute("UPDATE jobs SET spec=?", (json.dumps(objective["jobs"][0]),))
        result = learning.analyze(self.state, "run")
        self.assertFalse(result["projections"])
        self.assertIn("stale", result["reason"])

    def test_repeated_rejections_ranked_without_disclosing_output(self):
        for run in ("earlier", "second"):
            self.submit(run)
            self.step(2, " ", run)
        self.submit(jobs=[self.job, dict(self.job, id="b"), dict(self.job, id="c")])
        with patch.object(scheduler.resources, "capacity", return_value=(3, "")):
            self.execute.side_effect = [" ", " ", "wrong"]
            self.assertEqual(3, scheduler.step(self.state, "run", concurrency=3))
        result = self.cli(1)
        self.assertEqual(3, result["measured"]["failed"])
        self.assertFalse(result["projections"])
        invalid, missing = result["recommendations"]
        self.assertEqual(("invalid output", 2, 2, 2),
                         tuple(invalid[k] for k in ("category", "count", "prior_count", "prior_runs")))
        self.assertEqual("required text missing", missing["category"])
        self.assertIn("UTF-8", invalid["action"])
        self.assertNotIn("wrong", json.dumps(result))

    def test_retried_adapter_uses_both_durations_without_relaunch(self):
        self.submit()
        self.step(2, RuntimeError("PRIVATE"))
        token = self.state.get("run")["jobs"][0]["token"]
        self.state.reconcile("run", "a", token, "pending", "PRIVATE")
        self.now += 4
        self.step(3)
        result = learning.analyze(self.state, "run")
        self.assertEqual(2, self.execute.call_count)
        self.assertNotIn(token, json.dumps(result))
        self.assertEqual(9, result["measured"]["elapsed_seconds"])
        self.assertEqual(1, result["measured"]["retries"])
        self.assertEqual(1, result["recommendations"][0]["retries"])
        self.assertEqual(2, result["recommendations"][0]["incident_seconds"])
        self.assertEqual(5, result["projections"][0]["seconds"])

    def test_unknown_spend_and_missing_attempt_event(self):
        self.submit(jobs=[dict(self.job, kind="draft", prompt="PRIVATE", model="test-model")])
        self.step(1, agent=True)
        result = learning.analyze(self.state, "run")
        self.assertEqual(1, result["measured"]["reserved_agent_calls"])
        self.assertIsNone(result["measured"]["agent_calls"])
        self.assertIsNone(result["measured"]["tokens"])
        self.assertIsNone(result["measured"]["usd"])
        with self.state.transaction() as db:
            db.execute("DELETE FROM events WHERE kind='claimed'")
        self.assertFalse(learning.analyze(self.state, "run")["projections"])

    def test_existing_database_reopens_with_indexes_and_same_receipts(self):
        self.submit()
        self.step(1)
        events = self.state.events("run")
        with self.state.transaction() as db:
            db.execute("DROP INDEX events_run")
            db.execute("DROP INDEX jobs_status_expires")
        for _ in range(2):
            reopened = State(self.root)
            self.assertEqual(events, reopened.events("run"))
            with reopened.transaction() as db:
                names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
                self.assertTrue({"events_run", "jobs_status_expires"} <= names)
            self.assertTrue(learning.analyze(reopened, "run")["projections"])

    def test_cancelled_reservation_is_distinct_from_failure(self):
        self.submit()
        token = self.state.claim("run", "a")
        data = {"token": token, "attempt": 1, "reason": "PRIVATE"}
        with self.state.transaction() as db:
            db.execute("UPDATE jobs SET status='pending',token=NULL,expires=NULL")
            db.execute("INSERT INTO events(run,job,kind,at,data) VALUES ('run','a','cancelled',101,?)",
                       (json.dumps(data),))
        self.now += 2
        self.step(3)
        report = learning.analyze(self.state, "run")
        self.assertEqual(1, report["measured"]["cancelled"])
        self.assertEqual(0, report["measured"]["failed"])
        self.assertEqual(2, report["measured"]["attempts"])
        self.assertEqual(4, report["projections"][0]["seconds"])
        self.assertIn("budget", report["recommendations"][0]["action"])

    def test_uncertain_and_pending_work_are_never_compared_or_expired(self):
        self.submit()
        self.state.claim("run", "a", ttl=1)
        self.now += 10
        before = self.state.events("run")
        self.assertFalse(learning.analyze(self.state, "run")["projections"])
        self.assertEqual(before, self.state.events("run"))
        self.state.expire()
        self.assertEqual(1, learning.analyze(self.state, "run")["measured"]["uncertain"])
