"""A4 admission against disposable stores. Every adapter is a test double."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import runpy
import shutil
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import patch

from auto_support import HARNESS

from autonomy import scheduler
from autonomy.state import State, StateError


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = State(self.root)
        self.agents = [{"id": name, "kind": "draft", "model": "test-model", "prompt": "private draft"} for name in "ab"]
        self.local = [{"id": name, "kind": "check"} for name in "xy"]
        self.execute = self.enterContext(patch.object(scheduler.runtime, "execute", return_value="ok"))
        self.capacity = self.enterContext(patch("autonomy.resources.capacity",
                                                side_effect=lambda root, requested, limits: (requested, "")))

    def submit(self, jobs, run="run", **limits):
        scheduler.submit(self.state, {"id": run, "goal": "Bound launches", "jobs": jobs, "limits": limits})

    def usage(self, attempts, calls, seconds, run="run"):
        summary = scheduler.summary(State(self.root), run)
        budget = summary["budget"]
        self.assertEqual((attempts, calls, seconds),
                         (budget["attempts"], budget["agent_calls"], budget["reserved_seconds"]))
        self.assertEqual(attempts, sum(job["attempts"] for job in summary["jobs"]))
        self.assertEqual(attempts, sum(e["kind"] == "budget_reserved" for e in self.state.events(run)))
        return summary

    def test_reject_ambiguous_spend_or_invalid_limits_before_storage(self):
        for key, bad in (("max_agent_calls", -1), ("max_agent_calls", 129), ("max_agent_calls", True),
                         ("max_attempts", 0), ("max_attempts", 1025), ("max_attempts", "1"),
                         ("max_seconds", 0), ("max_seconds", 307201), ("max_seconds", 1.5),
                         ("max_usd", 10), ("max_tokens", 10000), ("allow_agent", True)):
            with self.subTest(key=key, value=bad):
                with self.assertRaises(ValueError):
                    self.submit(self.agents, **{key: bad})
                with self.assertRaisesRegex(StateError, "unknown run"):
                    self.state.get("run")
        self.execute.assert_not_called()

    def test_draft_ceilings_reserved_before_parallel_launch_and_replay(self):
        for field, amount in (("context_bytes", 400), ("output_tokens", 128)):
            name = "max_" + field
            jobs = [dict(j, **{name: amount}) for j in self.agents]
            self.submit(jobs, field, max_agent_calls=2, **{name: amount * 2 - 1})
            self.assertEqual(1, scheduler.step(self.state, field, allow_agent=True, concurrency=2))
            self.assertEqual(0, scheduler.step(State(self.root), field, allow_agent=True))
            result = scheduler.summary(self.state, field, allow_agent=True)
            self.assertEqual("blocked", result["status"])
            self.assertIn(name, result["reason"])
            self.assertEqual(amount, result["budget"]["reserved_" + field])

    def test_flag_alone_never_authorizes_unbounded_calls(self):
        self.submit(self.agents)
        with self.assertRaisesRegex(StateError, "budget|agent"):
            scheduler.step(self.state, "run", allow_agent=True)
        self.assertEqual(0, self.usage(0, 0, 0)["budget"]["max_agent_calls"])
        self.execute.assert_not_called()

    def test_cli_opt_in_applies_only_to_current_step(self):
        script = self.root / "entry/harness.py"
        script.parent.mkdir()
        shutil.copyfile(HARNESS / "harness.py", script)
        self.submit(self.agents, max_agent_calls=2, timeout=7)

        def step(*flags):
            out = StringIO()
            with patch("sys.argv", [str(script), "autonomy", "step", "run", *flags]), redirect_stdout(out):
                try:
                    runpy.run_path(str(script), run_name="__main__")
                except SystemExit as exc:
                    self.assertIn(exc.code, (None, 0, 1))
            self.assertNotIn("private draft", out.getvalue())
            return json.loads(out.getvalue())

        self.assertEqual(0, step()["attempted"])
        self.execute.assert_not_called()
        self.assertEqual(1, step("--allow-agent")["attempted"])
        self.assertIs(True, self.execute.call_args.kwargs["allow_agent"])
        self.assertEqual(0, step()["attempted"])
        self.usage(1, 1, 7)
        self.assertEqual("succeeded", step("--allow-agent")["status"])
        self.usage(2, 2, 14)

    def test_last_call_cannot_be_reused_in_batch_or_after_replay(self):
        self.submit(self.agents, max_agent_calls=1, timeout=5)
        self.assertEqual(1, scheduler.step(self.state, "run", allow_agent=True, concurrency=2))
        self.submit(self.agents, max_agent_calls=1, timeout=5)
        self.assertEqual(0, scheduler.step(State(self.root), "run", allow_agent=True))
        summary = self.usage(1, 1, 5)
        self.assertEqual("blocked", summary["status"])
        self.assertIn("agent", summary["reason"])
        self.execute.assert_called_once()

    def test_simultaneous_snapshots_cannot_spend_the_last_call_twice(self):
        # Both schedulers see two free slots and one authorized call before either can claim.
        self.submit(self.agents, max_agent_calls=1)
        ready = Barrier(2, timeout=5)

        def slots(root, requested, limits):
            ready.wait()
            return requested, ""

        self.capacity.side_effect = slots
        with ThreadPoolExecutor(2) as pool:
            steps = [pool.submit(scheduler.step, State(self.root), "run", allow_agent=True, concurrency=2)
                     for _ in range(2)]
            self.assertEqual([0, 1], sorted(step.result() for step in steps))
        self.execute.assert_called_once()
        self.assertEqual("blocked", self.usage(1, 1, 60)["status"])

    def test_uncertain_claim_holds_global_slot_until_reconciliation(self):
        self.submit(self.agents[:1], max_agent_calls=1)
        self.submit(self.local[:1], "other")
        self.execute.side_effect = TimeoutError()
        self.assertEqual(1, scheduler.step(self.state, "run", allow_agent=True))
        self.execute.side_effect = None
        reopened = State(self.root)
        self.assertEqual(0, scheduler.step(reopened, "other"))
        self.assertEqual("throttled", self.usage(0, 0, 0, "other")["status"])
        token = reopened.get("run")["jobs"][0]["token"]
        reopened.reconcile("run", "a", token, "failed", "confirmed exit")
        self.assertEqual(1, scheduler.step(reopened, "other"))
        self.assertEqual("succeeded", self.usage(1, 0, 60, "other")["status"])
        self.usage(1, 1, 60)

    def test_failed_or_uncertain_work_is_charged_even_after_reconciliation(self):
        for run, failure in (("uncertain", TimeoutError()), ("failed", RuntimeError())):
            with self.subTest(status=run):
                self.execute.side_effect = failure
                self.submit(self.agents[:1], run, max_agent_calls=1, timeout=3)
                self.assertEqual(1, scheduler.step(self.state, run, allow_agent=True))
                self.assertEqual(run, self.usage(1, 1, 3, run)["status"])
                reopened = State(self.root)
                token = reopened.get(run)["jobs"][0]["token"]
                reopened.reconcile(run, "a", token, "pending", "confirmed exit")
                self.assertEqual(0, scheduler.step(reopened, run, allow_agent=True))
                self.assertEqual("blocked", self.usage(1, 1, 3, run)["status"])
        self.assertEqual(2, self.execute.call_count)

    def test_attempt_and_time_ceiling_reserve_full_timeout(self):
        for run, limits, expected in (("attempt", {"max_attempts": 1}, 1),
                                      ("short", {"max_seconds": 9}, 1),
                                      ("exact", {"max_seconds": 10}, 2)):
            with self.subTest(run=run):
                self.submit(self.local, run, timeout=5, **limits)
                self.assertEqual(expected, scheduler.step(self.state, run, concurrency=2))
                self.assertEqual(0, scheduler.step(State(self.root), run))
                result = self.usage(expected, 0, 5 * expected, run)
                self.assertEqual("succeeded" if expected == 2 else "blocked", result["status"])
                if expected == 1:
                    self.assertTrue(result["reason"])
                    self.assertIn("budget_blocked", [e["kind"] for e in self.state.events(run)])

    def test_pressure_holds_without_charging_and_recovery_limits_width(self):
        self.submit(self.local, min_vram_mib=512)
        self.capacity.side_effect = None
        self.capacity.return_value = (0, "pressure")
        self.assertEqual(0, scheduler.step(self.state, "run", concurrency=2))
        self.execute.assert_not_called()
        self.assertEqual("throttled", self.usage(0, 0, 0)["status"])
        self.assertIn("throttled", [e["kind"] for e in self.state.events("run")])
        self.capacity.return_value = (1, "")
        self.assertEqual(1, scheduler.step(State(self.root), "run", concurrency=2))
        self.assertEqual(1, scheduler.step(State(self.root), "run", concurrency=2))
        self.assertEqual("succeeded", self.usage(2, 0, 120)["status"])

    def test_simultaneous_steps_share_a_single_slot_across_runs(self):
        entered, release = Event(), Event()

        def hold(root, job, inputs, **options):
            if job["id"] == "x":
                entered.set()
                self.assertTrue(release.wait(10))
            return "ok"

        self.execute.side_effect = hold
        self.submit(self.local, concurrency=1)
        self.submit(self.local[1:], "other")
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(scheduler.step, self.state, "run")
            try:
                self.assertTrue(entered.wait(5))
                self.usage(1, 0, 60)
                for run in ("run", "other"):
                    self.assertEqual(0, scheduler.step(State(self.root), run))
                self.usage(0, 0, 0, "other")
                self.execute.assert_called_once()
            finally:
                release.set()
            self.assertEqual(1, first.result())
        self.assertEqual(1, scheduler.step(self.state, "other"))
        self.assertEqual(1, scheduler.step(self.state, "run"))
        self.assertEqual("succeeded", self.usage(2, 0, 120)["status"])
