"""Integration checks for adopted rules, gated jobs and private usage across projects."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from auto_support import HARNESS
from autonomy import draft, learning, scheduler, worker
from autonomy.state import State
import metrics


class Measurements(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = State(self.root)
        self.job = dict(id="reply", kind="draft", provider="anthropic", model="example", prompt="private request")
        self.model = "anthropic/example"
        self.rates = dict(input=2, output=5, cache_read=1, cache_write=3)
        self.spec = dict(id="project", goal="private", jobs=[self.job],
                         rates={self.model: self.rates}, limits=dict(max_agent_calls=2))
        self.text = draft.DraftText("private output", dict(self.job, input="12345"),
                                    dict(input_tokens=100, output_tokens=40, cache_read_tokens=30,
                                         cache_write_tokens=20, total_tokens=190))
        self.enterContext(patch.object(scheduler.resources, "capacity", return_value=(1, "")))

    def measure(self, reply):
        scheduler.submit(self.state, self.spec)
        with patch.object(scheduler.runtime, "execute", return_value=reply):
            self.assertEqual(1, scheduler.step(self.state, "project", allow_agent=True))
        result = learning.analyze(self.state, "project")
        totals = metrics.automatic(self.root)
        self.assertNotIn("private", json.dumps([result, totals]))
        for field in ("context_bytes", "tokens", "estimated_usd", "agent_calls", "replies_by_model"):
            self.assertEqual(totals[field], result["measured"][field])
        return result

    def test_usage_kept_even_when_acceptance_rejects_reply(self):
        self.job["requires"] = ["absent"]
        result = self.measure(self.text)
        self.assertEqual("failed", result["status"])
        m = result["measured"]
        self.assertEqual((190, 5, 1), (m["tokens"], m["context_bytes"], m["agent_calls"]))
        self.assertEqual({self.model: 1}, m["replies_by_model"])
        self.assertAlmostEqual(0.00049, m["estimated_usd"])
        self.assertIsNone(m["usd"])
        self.assertEqual(0, scheduler.step(self.state, "project", allow_agent=True))

    def test_missing_price_stays_unknown_and_text_is_unmodified(self):
        del self.rates["cache_write"]
        result = self.measure(self.text)
        self.assertEqual("succeeded", result["status"])
        self.assertIsNone(result["measured"]["estimated_usd"])
        self.assertEqual(190, result["measured"]["tokens"])
        saved = self.state.get("project")["jobs"][0]["result"]
        self.assertEqual(self.text, saved["text"])
        self.assertNotIn("usage", json.dumps(saved))

    def test_missing_measurements_never_count_as_free(self):
        result = self.measure("no counters")
        self.assertIsNone(result["measured"]["tokens"])
        self.assertIsNone(result["measured"]["estimated_usd"])
        self.assertIsNone(result["measured"]["agent_calls"])

    def test_rate_card_is_per_approved_model_and_bounded(self):
        for bad in (None, [], {"bad": self.rates}, {self.model: True},
                    *({self.model: dict(self.rates, input=v)} for v in (True, -1, float("nan"), 1e30))):
            with self.assertRaises(ValueError):
                scheduler.submit(self.state, dict(self.spec, rates=bad))

    def test_in_flight_attempt_does_not_count_as_a_timed_run(self):
        self.spec = dict(id="busy", goal="Local only", jobs=[dict(id="a", kind="check"),
                         dict(id="b", kind="report", deps=["a"])])
        scheduler.submit(self.state, self.spec)
        with patch.object(scheduler.runtime, "execute", return_value="ok"):
            scheduler.step(self.state, "busy")
        self.assertTrue(self.state.claim("busy", "b"))
        self.assertEqual(0, metrics.automatic(self.root)["timed_runs"])

    def test_worker_capacity_probe_once_per_successful_batch(self):
        self.spec = dict(id="probe", goal="Local only", jobs=[dict(id="a", kind="check"),
                         dict(id="b", kind="report", deps=["a"])])
        scheduler.submit(self.state, self.spec)
        with patch.object(scheduler.runtime, "execute", return_value="ok"):
            self.assertEqual("succeeded", worker.work(self.state, "probe")["status"])
        self.assertEqual(2, scheduler.resources.capacity.call_count)
        self.assertEqual(0, metrics.automatic(self.root)["estimated_usd"])


class Integration(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / "app"
        self.root.mkdir()
        self.cli = self.root / ".harness/harness.py"
        self.script = HARNESS.parents[2] / "scripts/setup.py"

    def call(self, *args, ok=True):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", *args], cwd=self.root,
                                capture_output=True, encoding="utf8", timeout=30)
        self.assertEqual(result.returncode == 0, ok, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout if ok else result.stderr

    def test_adopt_plan_review_replay_and_block_source_drift(self):
        (self.root / "docs").mkdir()
        (self.root / "tests").mkdir()
        (self.root / "docs/architecture.md").write_text("Only one booking may reserve the last seat.")
        (self.root / "tests/test_reservation.py").write_text("def test_last_seat_reservation(): pass")
        source = self.root / "reservation.py"
        source.write_text("version = 1")
        self.call(self.script, self.root, "--adopt", "reservation", "--client", "both", "--apply")
        self.call(self.cli, "gate", "init", "--owner", "dev", "--reviewer", "peer",
                  "--source", "reservation.py", "--apply")
        self.call(self.cli, "plan", "race", "--brief", "Fix reservation race", "--save")
        brief = self.call(self.cli, "context", "race", "--role", "ph-local-reservation")
        self.assertIn("Race two bookings", brief)
        self.assertIn("test -> review", brief)
        spec = self.root / "review.json"
        spec.write_text(json.dumps(dict(id="release", goal="test review", jobs=[
            dict(kind="gate", id="proof", task="race", requires=["PASS gates"]),
            dict(kind="context", id="brief", task="race", deps=["proof"], role="ph-local-reservation",
                 budget=100, requires=["ph_local_reservation"], forbids=["ph_reviewer"])])))
        self.call(self.cli, "check", "--task", "race", ok=False)
        self.call(self.cli, "autonomy", "start", spec, ok=False)
        folder = self.root / ".harness/local/proof/race"
        folder.mkdir(parents=True)
        (folder / "tests.txt").write_text("FAILURE CASE PASS\nCONTROL PASS\n")
        (folder / "review.txt").write_text("APPROVED\n")
        for stage in ("test", "review"):
            self.call(self.cli, "gate", "pass", "race", stage, "--reviewer", "peer")
        self.call(self.cli, "check", "--task", "race")
        self.call(self.cli, "autonomy", "start", spec)
        self.call(self.cli, "autonomy", "worker", "release")
        measure = json.loads(self.call(self.cli, "autonomy", "analyze", "release"))["measured"]
        self.assertEqual(1, measure["truncated_briefs"])
        self.assertGreater(measure["brief_bytes"], 100)
        source.write_text("version = 2")
        self.call(self.cli, "check", "--task", "race", ok=False)
        self.call(self.cli, "autonomy", "bundle", "release", ok=False)
        status = json.loads(self.call(self.cli, "autonomy", "status", "release"))
        self.assertEqual("blocked", status["status"])
        self.assertTrue(all(j["status"] == "blocked" for j in status["jobs"]))

    def test_comparison_is_read_only_and_unknown_is_preserved(self):
        self.call(self.script, self.root, "--apply")
        other = self.base / "second"
        self.call(self.script, other, "--apply")
        self.call(self.cli, "usage", "onboarding", "--seconds", "3", "--usd", "0.25",
                  "--tokens", "123", "--context-bytes", "80", "--rework")
        for option, bad in [("--tokens", "-1"), ("--usd", "inf"), ("--context-bytes", "-1")]:
            self.call(self.cli, "usage", "onboarding", "--seconds", "1", option, bad, ok=False)
        data = json.loads(self.call(self.cli, "dashboard", "--json", "--project", other))
        self.assertEqual(dict(seconds=3, usd=0.25, tokens=123, context_bytes=80, rework_seconds=3),
                         data[0]["tasks"]["onboarding"])
        self.assertEqual({}, data[1]["tasks"])
        self.assertFalse((other / ".harness/local").exists())
        self.call(self.cli, "usage", "onboarding", "--seconds", "2")
        data = json.loads(self.call(self.cli, "dashboard", "--json"))
        self.assertIsNone(data[0]["tasks"]["onboarding"]["usd"])
        self.call(self.cli, "dashboard", "--project", self.root, ok=False)

    def test_context_single_long_line_has_hard_byte_limit(self):
        self.call(self.script, self.root, "--apply")
        self.call(self.cli, "plan", "long", "--brief", "Example", "--save")
        with (self.root / ".harness/tasks/long.md").open("a", encoding="utf8") as stream:
            stream.write("é" * 40000)
        result = self.call(self.cli, "context", "long")
        self.assertLessEqual(len(result.strip().encode()), 32768)
        self.assertTrue(result.strip().endswith("[truncated]"))
