"""Worker lifecycle against disposable SQLite runs, local scripts and adapter doubles."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from auto_support import HARNESS

from autonomy import scheduler, worker
from autonomy.state import State, StateError


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = State(self.root)
        self.script = self.root / "entry/harness.py"
        self.script.parent.mkdir()
        shutil.copyfile(HARNESS / "harness.py", self.script)
        self.adapter = self.root / ".harness/harness.py"
        self.adapter.write_text("import sys\nassert sys.argv[1:] == ['check']\nprint('fixture ok')\n")
        self.jobs = [{"id": "check", "kind": "check", "requires": ["fixture ok"]},
                     {"id": "brief", "kind": "report", "deps": ["check"]}]
        self.capacity = self.enterContext(patch("autonomy.resources.capacity", return_value=(1, "")))

    def submit(self, **limits):
        scheduler.submit(self.state, {"id": "pilot", "goal": "Review checks",
                                      "jobs": self.jobs, "limits": limits})

    def cli(self, *args, fails=False):
        out, err = StringIO(), StringIO()
        code = 0
        with (patch("sys.argv", [str(self.script), "autonomy", *map(str, args)]),
              redirect_stdout(out), redirect_stderr(err)):
            try:
                runpy.run_path(str(self.script), run_name="__main__")
            except SystemExit as exc:
                code = exc.code
                if isinstance(code, str):
                    print(code, file=err)
        self.assertEqual(fails, bool(code), (args, code, out.getvalue(), err.getvalue()))
        if err.getvalue():
            self.assertTrue(fails)
            return err.getvalue()
        return json.loads(out.getvalue())

    def work(self, status, attempts, **kwargs):
        result = worker.work(State(self.root), "pilot", **kwargs)
        self.assertEqual(status, result["status"])
        self.assertEqual(attempts, [job["attempts"] for job in self.state.get("pilot")["jobs"]])
        self.assertEqual(sum(attempts), result["budget"]["attempts"])
        self.assertEqual(status == "succeeded", "bundle" in result)
        return result

    def test_enqueue_only_then_cli_completes_and_rechecks_source_on_restart(self):
        objective = self.root / "approved.json"
        objective.write_text(json.dumps({"id": "pilot", "goal": "Review checks", "jobs": self.jobs}))
        with patch("subprocess.Popen", side_effect=AssertionError("start launched work")):
            result = self.cli("start", objective)
        self.assertEqual([0, 0], [j["attempts"] for j in result["jobs"]])
        self.assertEqual("succeeded", self.cli("worker", "pilot")["status"])
        jobs = self.state.get("pilot")["jobs"]
        self.assertEqual("## check\nfixture ok\n\n", jobs[1]["result"]["text"])
        self.work("succeeded", [1, 1])
        self.adapter.write_text("raise SystemExit(1)\n")
        self.work("blocked", [1, 1])

    def test_transient_failure_retries_once_and_preserves_failure_receipt(self):
        self.submit()
        execute = scheduler.runtime.execute

        def flaky(*args, **kwargs):
            if adapter.call_count == 1:
                raise OSError("private diagnostic")
            return execute(*args, **kwargs)

        with patch.object(scheduler.runtime, "execute", side_effect=flaky) as adapter:
            self.work("succeeded", [2, 1])
        failed, = [e for e in self.state.events("pilot") if e["kind"] == "failed"]
        self.assertEqual(1, failed["data"]["attempt"])
        self.assertTrue(failed["data"]["retryable"])
        self.assertTrue(failed["data"]["reason"])
        self.assertNotIn("private diagnostic", json.dumps(failed))
        self.assertEqual(2, self.state.get("pilot")["jobs"][0]["result"]["manifest"]["attempt"])

    def test_retry_limit_survives_restart_and_does_not_release_dependency(self):
        self.submit()
        with patch.object(scheduler.runtime, "execute", side_effect=RuntimeError()) as execute:
            for _ in range(2):
                self.work("failed", [2, 0])
            self.assertEqual(2, execute.call_count)
        failures = [e["data"] for e in self.state.events("pilot") if e["kind"] == "failed"]
        self.assertEqual([1, 2], [f["attempt"] for f in failures])
        self.assertTrue(all(f["reason"] for f in failures))

    def test_retry_cannot_overrun_approved_budget(self):
        self.submit(max_attempts=1)
        with patch.object(scheduler.runtime, "execute", side_effect=OSError()) as execute:
            result = worker.work(self.state, "pilot")
            self.assertIn(result["status"], ("blocked", "failed"))
            self.assertEqual(1, result["budget"]["attempts"])
            execute.assert_called_once()

    def test_rejected_text_is_final_even_on_restart(self):
        self.submit()
        with patch.object(scheduler.runtime, "execute", return_value="wrong output") as execute:
            self.assertEqual("failed", self.cli("worker", "pilot", fails=True)["status"])
            self.work("failed", [1, 0])
            execute.assert_called_once()
        self.assertIn("required", self.state.get("pilot")["jobs"][0]["result"]["error"])

    def test_successful_process_with_invalid_output_is_rejected_once(self):
        self.adapter.write_text("print('   ')\n")
        self.submit()
        self.work("failed", [1, 0])
        self.assertFalse(self.state.get("pilot")["jobs"][0]["result"].get("retryable"))

    def test_model_permission_is_explicit_and_failure_never_retries(self):
        self.jobs = [{"id": "draft", "kind": "draft", "model": "test-model", "prompt": "private request"}]
        self.submit(max_agent_calls=2)
        with patch.object(scheduler.runtime, "execute", side_effect=RuntimeError()) as execute:
            self.work("blocked", [0])
            execute.assert_not_called()
            self.work("failed", [1], allow_agent=True)
            self.work("failed", [1], allow_agent=True)
            execute.assert_called_once()

    def test_timeout_stays_held_until_matching_explicit_exit_attestation(self):
        self.submit()
        with patch.object(scheduler.runtime, "execute", side_effect=TimeoutError()) as execute:
            self.work("uncertain", [1, 0])
            self.work("uncertain", [1, 0])
            execute.assert_called_once()
        args = ("reconcile", "pilot", "--job", "check", "--attempt")
        evidence = ("--evidence", "Verified process tree exited")
        for flags in (("1", *evidence), ("1", "--confirm-exit", "--evidence", "  "),
                      ("2", *evidence, "--confirm-exit")):
            self.cli(*args, *flags, fails=True)
            self.assertEqual("uncertain", self.state.get("pilot")["jobs"][0]["status"])
        self.cli(*args, "1", *evidence, "--confirm-exit")
        self.assertEqual("pending", self.state.get("pilot")["jobs"][0]["status"])
        self.cli(*args, "1", *evidence, "--confirm-exit", fails=True)
        self.work("succeeded", [2, 1])

    def test_worker_process_dies_after_claim_before_acknowledgement(self):
        self.submit()
        probe = """import os, sys
from autonomy import scheduler, worker
from autonomy.state import State
scheduler.runtime.execute = lambda *a, **kw: os._exit(17)
scheduler.resources.capacity = lambda *a: (1, '')
worker.work(State(sys.argv[1], clock=lambda: 1), 'pilot')
"""
        child = subprocess.run([sys.executable, "-B", "-c", probe, str(self.root)],
                               cwd=HARNESS, capture_output=True, timeout=15)
        self.assertEqual(17, child.returncode, child.stderr)
        with patch.object(scheduler.runtime, "execute", side_effect=AssertionError("duplicate dispatch")):
            self.work("uncertain", [1, 0])
        worker.reconcile(self.state, "pilot", "check", 1, "Fixture process exited 17", confirm_exit=True)
        self.work("succeeded", [2, 1])

    def test_second_worker_refused_and_pause_after_claim_stops_next_batch(self):
        self.submit()
        entered, release = Event(), Event()

        def hold(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(10))
            return "fixture ok"

        with patch.object(scheduler.runtime, "execute", side_effect=hold), ThreadPoolExecutor(1) as pool:
            first = pool.submit(worker.work, self.state, "pilot")
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(StateError):
                    worker.work(State(self.root), "pilot")
                self.state.control("pilot", "paused")
            finally:
                release.set()
            self.assertEqual("paused", first.result()["status"])
        self.work("paused", [1, 0])
        self.state.control("pilot", "active")
        self.work("succeeded", [1, 1])

    def test_stop_in_flight_is_terminal(self):
        self.submit()

        def stop(*args, **kwargs):
            self.state.control("pilot", "stopped")
            return "fixture ok"

        with patch.object(scheduler.runtime, "execute", side_effect=stop) as execute:
            self.work("stopped", [1, 0])
            self.work("stopped", [1, 0])
            execute.assert_called_once()
        with self.assertRaises(StateError):
            self.state.control("pilot", "active")

    def test_pressure_backs_off_and_returns_without_charges(self):
        self.submit()
        self.capacity.return_value = (0, "pressure")
        with (patch.object(scheduler.runtime, "execute", side_effect=AssertionError("unexpected launch")),
              patch("time.sleep") as sleep):
            self.work("throttled", [0, 0])
        self.assertTrue(0 < sleep.call_count <= 3)
        self.assertTrue(all(c.args[0] > 0 for c in sleep.call_args_list))
        self.capacity.return_value = (1, "")
        self.work("succeeded", [1, 1])

    def test_detach_does_not_reuse_stale_acknowledgement_or_relaunch(self):
        self.submit()
        self.state.record("pilot", "worker_started", {"pid": 35})
        with patch("subprocess.Popen") as launch:
            launch.return_value.pid = 35
            launch.return_value.poll.return_value = 1
            with self.assertRaisesRegex(StateError, "unconfirmed"):
                worker.detach(self.state, "pilot")
            launch.assert_called_once()
        self.assertEqual([0, 0], [j["attempts"] for j in self.state.get("pilot")["jobs"]])

    def test_late_detached_child_cannot_dispatch_after_startup_timeout(self):
        self.submit()
        with (patch("subprocess.Popen") as launch,
              patch("autonomy.worker.time.monotonic", side_effect=[0, 20])):
            launch.return_value.poll.return_value = None
            launch.return_value.pid = 58
            with self.assertRaisesRegex(StateError, "unconfirmed"):
                worker.detach(self.state, "pilot")
            launch.assert_called_once()
            env = launch.call_args.kwargs.get("env", dict(os.environ))
        with (patch.dict(os.environ, env, clear=True),
              patch.object(scheduler.runtime, "execute", side_effect=AssertionError("late dispatch"))):
            with self.assertRaisesRegex(StateError, "cancelled|expired"):
                worker.work(State(self.root), "pilot")
        self.assertEqual([0, 0], [j["attempts"] for j in self.state.get("pilot")["jobs"]])
        self.work("succeeded", [1, 1])
