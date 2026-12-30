"""Exercise scheduler boundaries with disposable databases and controlled adapters."""
import json
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

import auto_support  # noqa: F401 - load the template package

from autonomy import scheduler, worker
from autonomy.state import State, StateError


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch("autonomy.resources.capacity", side_effect=lambda root, n, caps: (n, "")))
        self.state = State(self.root)
        self.check = {"id": "a", "kind": "check", "resources": ["desk"]}
        self.report = {"id": "report", "kind": "report", "deps": ["a"]}
        self.spec = {"id": "run", "goal": "Inspect validation", "jobs": [self.check, self.report]}
        self.execute = self.enterContext(patch.object(scheduler.runtime, "execute", return_value="checked"))

    def test_full_objective_validated_before_creation(self):
        for invalid in (
            {"goal": " "}, {"cmd": "check"}, {"jobs": []}, {"jobs": [self.check] * 129},
            {"limits": {"timeout": True}}, {"limits": {"timeout": 301}},
            {"limits": {"concurrency": 0}}, {"limits": {"other": 3}},
            {"jobs": [self.check, dict(self.report, deps=["missing"])]},
            {"jobs": [self.check, dict(self.report, kind="shell")]},
            {"jobs": [self.check, dict(self.report, cmd="check")]},
            {"jobs": [self.check, dict(self.report, resources=["Desk", "desk"])]},
            {"jobs": [self.check, dict(self.report, resources=["../file"])]},
            {"jobs": [self.check, dict(self.report, requires=[""])]},
            {"jobs": [self.check, dict(self.report, forbids="error")]},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                scheduler.submit(self.state, dict(self.spec, **invalid))
            with self.assertRaisesRegex(StateError, "unknown run"):
                self.state.get("run")
        self.assertEqual("run", scheduler.submit(self.state, self.spec))
        for bad in (0, 9, 1.5, True):
            with self.assertRaisesRegex(StateError, "concurrency"):
                scheduler.step(self.state, "run", concurrency=bad)
        self.execute.assert_not_called()

    def test_one_batch_in_order_and_direct_inputs_only(self):
        other = dict(self.check, id="b", resources=["DESK"])
        free = dict(self.check, id="c", resources=[])
        self.spec.update(jobs=[self.check, other, self.report, free], limits={"concurrency": 2, "timeout": 9})
        scheduler.submit(self.state, self.spec)
        overlap = Barrier(2, timeout=5)

        def execute(root, job, inputs, *, timeout, allow_agent):
            self.assertEqual(self.root, root)
            self.assertEqual(9, timeout)
            self.assertFalse(allow_agent)
            self.assertEqual({"a": "checked a"} if job == self.report else {}, inputs)
            overlap.wait()
            return "checked " + job["id"]

        self.execute.side_effect = execute
        self.assertEqual(2, scheduler.step(self.state, "run", concurrency=4))
        self.assertEqual(["a", "c"], [e["job"] for e in self.state.events("run") if e["kind"] == "claimed"])
        self.assertEqual(2, scheduler.step(self.state, "run", concurrency=4))
        scheduler.submit(State(self.root), self.spec)
        self.assertEqual(0, scheduler.step(self.state, "run"))
        self.assertEqual(4, self.execute.call_count)
        self.assertEqual("succeeded", scheduler.summary(self.state, "run")["status"])
        with self.assertRaisesRegex(StateError, "changed"):
            scheduler.submit(self.state, dict(self.spec, limits={"timeout": 8}))

    def test_failed_dependency_never_launches_report(self):
        scheduler.submit(self.state, self.spec)
        self.execute.side_effect = RuntimeError("private output")
        self.assertEqual(1, scheduler.step(self.state, "run"))
        self.assertEqual(0, scheduler.step(self.state, "run"))
        result = scheduler.summary(self.state, "run")
        self.assertEqual("failed", result["status"])
        self.assertEqual([1, 0], [j["attempts"] for j in result["jobs"]])
        self.assertNotIn("private output", json.dumps(result))

    def test_timeout_immediately_holds_claim_across_reopens(self):
        scheduler.submit(self.state, self.spec)
        scheduler.submit(self.state, dict(self.spec, id="other"))
        self.execute.side_effect = TimeoutError()
        self.assertEqual(1, scheduler.step(self.state, "run"))
        reopened = State(self.root)
        self.assertEqual("uncertain", scheduler.summary(reopened, "run")["status"])
        self.assertEqual("blocked", scheduler.summary(reopened, "other")["status"])
        self.assertEqual(0, scheduler.step(reopened, "other"))
        token = reopened.get("run")["jobs"][0]["token"]
        reopened.reconcile("run", "a", token, "pending", "operator verified exit")
        self.execute.side_effect = None
        self.assertEqual(1, scheduler.step(reopened, "other"))

    def test_changed_job_spec_rejected_before_any_claim(self):
        scheduler.submit(self.state, self.spec)
        with self.state.transaction() as db:
            db.execute("UPDATE jobs SET spec=? WHERE id='report'",
                       (json.dumps(dict(self.report, kind="check", deps=[])),))
        with self.assertRaisesRegex(StateError, "changed"):
            scheduler.step(self.state, "run")
        self.execute.assert_not_called()

    def delay_dispatch(self, after_claim):
        scheduler.submit(self.state, self.spec)
        claim = self.state.claim

        def delayed(*args, **kwargs):
            token = claim(*args, **kwargs)
            if token:
                after_claim(token)
            return token

        return patch.object(self.state, "claim", side_effect=delayed)

    def test_expired_at_dispatch_stays_uncertain_and_charged(self):
        self.state.clock = lambda: 10

        def expire(token):
            self.state.clock = lambda: 100  # default timeout plus 30 second lease margin

        with self.delay_dispatch(expire):
            self.assertEqual(1, scheduler.step(self.state, "run"))
        self.assertEqual(0, scheduler.step(self.state, "run"))
        self.execute.assert_not_called()
        result = scheduler.summary(self.state, "run")
        self.assertEqual("uncertain", result["status"])
        self.assertEqual(60, result["budget"]["reserved_seconds"])

    def test_replaced_claim_never_launches_or_finishes_new_attempt(self):
        self.state.clock = lambda: 10

        def replace(token):
            self.state.clock = lambda: 101
            other = State(self.root, clock=self.state.clock)
            other.reconcile("run", "a", token, "pending", "fixture did not start")
            self.replacement = other.claim("run", "a")

        with self.delay_dispatch(replace):
            self.assertEqual(1, scheduler.step(self.state, "run"))
        self.execute.assert_not_called()
        row = self.state.get("run")["jobs"][0]
        self.assertEqual(("claimed", self.replacement, 2), (row["status"], row["token"], row["attempts"]))

    def test_pause_before_dispatch_releases_resource_and_resume_charges_again(self):
        with self.delay_dispatch(lambda _: self.state.control("run", "paused")):
            self.assertEqual(1, scheduler.step(self.state, "run"))
        self.execute.assert_not_called()
        row = self.state.get("run")["jobs"][0]
        self.assertEqual(("pending", None, None, 1), (row["status"], row["token"], row["expires"], row["attempts"]))
        claimed, cancelled = [e for e in self.state.events("run") if e["kind"] in ("claimed", "cancelled")]
        self.assertEqual("cancelled", cancelled["kind"])
        self.assertEqual(claimed["data"]["token"], cancelled["data"]["token"])
        self.state.control("run", "active")
        self.assertEqual(1, scheduler.step(self.state, "run"))
        self.execute.assert_called_once()
        result = scheduler.summary(self.state, "run")
        self.assertEqual("succeeded", result["jobs"][0]["status"])
        self.assertEqual(2, result["budget"]["attempts"])

    def test_worker_stopped_before_dispatch_does_not_launch(self):
        with self.delay_dispatch(lambda _: self.state.control("run", "stopped")):
            result = worker.work(self.state, "run")
        self.assertEqual("stopped", result["status"])
        self.assertEqual("pending", result["jobs"][0]["status"])
        self.assertEqual(0, scheduler.step(self.state, "run"))
        self.execute.assert_not_called()

    def test_standalone_step_excludes_reconciliation_until_exit(self):
        self.state.clock = lambda: 10

        def competing_recovery(token):
            self.state.clock = lambda: 101
            with self.assertRaisesRegex(StateError, "already running"):
                worker.reconcile(self.state, "run", "a", 1, "still pending", confirm_exit=True)

        with self.delay_dispatch(competing_recovery):
            self.assertEqual(1, scheduler.step(self.state, "run"))
        self.execute.assert_not_called()
        worker.reconcile(self.state, "run", "a", 1, "fixture exited", confirm_exit=True)
        self.assertEqual(1, scheduler.step(self.state, "run"))
        self.execute.assert_called_once()

    def test_cancelled_draft_reservation_does_not_restore_last_call(self):
        self.spec.update(jobs=[{"id": "a", "kind": "draft", "model": "test-model", "prompt": "private draft"}],
                         limits={"max_agent_calls": 1})
        with self.delay_dispatch(lambda _: self.state.control("run", "paused")):
            self.assertEqual(1, scheduler.step(self.state, "run", allow_agent=True))
        self.state.control("run", "active")
        self.assertEqual(0, scheduler.step(self.state, "run", allow_agent=True))
        self.execute.assert_not_called()
        result = scheduler.summary(self.state, "run", allow_agent=True)
        self.assertIn("max_agent_calls", result["reason"])
        self.assertEqual(1, result["budget"]["agent_calls"])
