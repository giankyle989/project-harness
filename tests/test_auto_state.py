"""A1 persistence and recovery checks. All roots, workers and clocks are disposable."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest

from auto_support import HARNESS

from autonomy.state import State, StateError


class StateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.now = 100
        self.state = self.reopen()
        self.objective = {"revision": "abc", "budget": 1}
        self.jobs = [{"id": "build", "resources": ["editor"]},
                     {"id": "review", "deps": ["build"]}]
        self.state.create("one", self.objective, self.jobs)

    def reopen(self):
        return State(self.root, clock=lambda: self.now)

    def job(self, name="build"):
        return next(j for j in self.reopen().get("one")["jobs"] if j["id"] == name)

    def test_contention_grants_exactly_one_token(self):
        start = Barrier(6, timeout=10)

        def contender(_):
            state = self.reopen()
            start.wait()
            return state.claim("one", "build")

        with ThreadPoolExecutor(max_workers=6) as pool:
            tokens = list(pool.map(contender, range(6)))
        self.assertEqual(5, tokens.count(None))
        winner = next(filter(None, tokens))
        self.assertEqual(winner, self.job()["token"])
        self.assertEqual(1, self.job()["attempts"])

    def test_abrupt_exit_requires_reconciliation_before_takeover(self):
        # Lose the worker without any Python shutdown hooks or a completion record.
        worker = """
import os, sys
from pathlib import Path
from autonomy.state import State
state = State(Path(sys.argv[1]), clock=lambda: 100)
token = state.claim('one', 'build', ttl=5)
state.checkpoint('one', 'build', token, {'page': 3})
os._exit(17)
"""
        process = subprocess.run([sys.executable, "-B", "-c", worker, str(self.root)],
                                 cwd=HARNESS, capture_output=True, timeout=20)
        self.assertEqual(17, process.returncode, process.stderr)
        old = self.job()["token"]
        self.assertTrue(old)
        self.state.create("two", self.objective, [{"id": "build", "resources": ["EDITOR"]}])
        self.now = 104
        self.assertEqual(0, self.state.expire())
        self.assertIsNone(self.state.claim("two", "build"))
        self.now = 105
        with self.assertRaisesRegex(StateError, "expired"):
            self.state.finish("one", "build", old, "succeeded", {"late": True})
        self.assertEqual(0, self.state.expire())
        kinds = [e["kind"] for e in self.state.events("one")]
        self.assertEqual(["created", "claimed", "checkpoint", "uncertain"], kinds)
        self.assertEqual("uncertain", self.job()["status"])
        self.assertIsNone(self.state.claim("one", "build"))
        self.assertIsNone(self.state.claim("two", "build"))
        with self.assertRaises(StateError):
            self.state.reconcile("one", "build", old, "pending", {})
        with self.assertRaises(StateError):
            self.state.reconcile("one", "build", "wrong", "pending", {"exit": 17})
        self.state.reconcile("one", "build", old, "pending", {"exit": 17})
        new = self.reopen().claim("one", "build")
        self.assertTrue(new)
        self.assertNotEqual(old, new)
        with self.assertRaisesRegex(StateError, "stale"):
            self.state.checkpoint("one", "build", old, {"page": 9})
        with self.assertRaisesRegex(StateError, "stale"):
            self.state.finish("one", "build", old, "failed", {"late": True})
        self.assertEqual({"page": 3}, self.job()["checkpoint"])
        self.assertEqual(2, self.job()["attempts"])
        self.state.finish("one", "build", new, "succeeded", {"page": 4})
        self.assertTrue(self.state.claim("two", "build"))

    def test_renew_expire_and_reconcile_preserve_ownership(self):
        for ttl in (0, -1, True, float("inf"), float("nan")):
            with self.subTest(ttl=ttl), self.assertRaisesRegex(StateError, "invalid (time|lease duration)"):
                self.state.claim("one", "build", ttl=ttl)
        token = self.state.claim("one", "build", ttl=1)
        self.assertEqual(105, self.state.renew("one", "build", token, ttl=5))
        self.now = 101
        self.assertEqual(0, self.reopen().expire())
        self.now = 105
        self.assertEqual(1, self.reopen().expire())
        self.assertEqual(0, self.state.expire())
        with self.assertRaisesRegex(StateError, "expired"):
            self.state.renew("one", "build", token)
        self.state.reconcile("one", "build", token, "failed", "missing output")
        self.assertIsNone(self.state.claim("one", "review"))
        with self.assertRaises(StateError):
            self.state.reconcile("one", "build", None, "pending", "retry")
        self.state.reconcile("one", "build", token, "pending", "retry")
        self.assertTrue(self.state.claim("one", "build"))

    def test_event_write_failure_rolls_back_claim(self):
        with self.state.transaction() as db:
            db.execute("""CREATE TRIGGER deny BEFORE INSERT ON events
                          BEGIN SELECT RAISE(ABORT, 'failed audit write'); END""")
        with self.assertRaisesRegex(StateError, "failed audit write"):
            self.state.claim("one", "build")
        self.assertEqual("pending", self.job()["status"])
        self.assertEqual(0, self.job()["attempts"])
        self.assertEqual(["created"], [e["kind"] for e in self.state.events("one")])
        with self.state.transaction() as db:
            db.execute("DROP TRIGGER deny")
        self.assertTrue(self.state.claim("one", "build"))

    def test_replay_cannot_change_or_repeat_completed_work(self):
        self.assertIsNone(self.state.claim("one", "review"))
        token = self.state.claim("one", "build")
        self.assertIsNone(self.state.claim("one", "review"))
        self.state.finish("one", "build", token, "succeeded", {"artifact": "a"})
        events = self.state.events("one")
        self.assertTrue(events)
        sequence = [e["seq"] for e in events]
        self.assertEqual(sorted(set(sequence)), sequence)
        state = self.reopen()
        state.create("one", dict(reversed(self.objective.items())), self.jobs)
        with self.assertRaisesRegex(StateError, "changed"):
            state.create("one", dict(self.objective, budget=2), self.jobs)
        with self.assertRaisesRegex(StateError, "changed"):
            state.create("one", self.objective, [self.jobs[0], {"id": "review"}])
        self.assertEqual(events, state.events("one"))
        self.assertIsNone(state.claim("one", "build"))
        with self.assertRaises(StateError):
            state.finish("one", "build", token, "failed", {"late": True})
        self.assertEqual({"artifact": "a"}, self.job()["result"])
        self.assertEqual(1, self.job()["attempts"])
        self.assertTrue(state.claim("one", "review"))

    def test_cross_job_token_and_failed_dependency(self):
        self.state.create("two", self.objective, [{"id": "other"}])
        token = self.state.claim("one", "build")
        wrong = self.state.claim("two", "other")
        with self.assertRaisesRegex(StateError, "stale"):
            self.state.finish("one", "build", wrong, "succeeded", {"artifact": "b"})
        self.state.finish("one", "build", token, "failed", {"reason": "missing"})
        self.assertIsNone(self.state.claim("one", "review"))
        self.assertEqual(0, self.job("review")["attempts"])

    def test_controls_survive_reopen_and_stop_is_terminal(self):
        for status in ("paused", "blocked"):
            self.state.control("one", status)
            self.assertIsNone(self.reopen().claim("one", "build"))
            self.state.control("one", "active")
        token = self.state.claim("one", "build")
        self.state.control("one", "stopped")
        self.reopen().finish("one", "build", token, "succeeded", {"artifact": "a"})
        with self.assertRaises(StateError):
            self.state.control("one", "active")
        self.assertIsNone(self.reopen().claim("one", "review"))
        self.assertEqual("stopped", self.state.get("one")["status"])

    def test_invalid_graph_leaves_run_id_available(self):
        for jobs in ([{"id": "a"}, {"id": "a"}], [{"id": "a", "deps": ["b"]}],
                     [{"id": "a", "deps": ["b"]}, {"id": "b", "deps": ["a"]}]):
            with self.subTest(jobs=jobs), self.assertRaises(StateError):
                self.state.create("two", self.objective, jobs)
        self.state.create("two", self.objective, self.jobs)
        self.assertEqual("active", self.state.get("two")["status"])

    def test_redirected_local_cannot_create_outside_storage(self):
        root = self.root / "redirect"
        (root / ".harness").mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(root / ".harness/local"))
        else:
            (root / ".harness/local").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(StateError, "unsafe storage"):
            State(root).create("two", self.objective, self.jobs)
        self.assertEqual([], list(outside.iterdir()))

    def test_hard_link_after_open_stops_writes(self):
        alias = self.root / "outside.db"
        alias.hardlink_to(self.root / ".harness/local/autonomy/state.sqlite3")
        before = alias.read_bytes()
        with self.assertRaisesRegex(StateError, "unsafe storage"):
            self.state.claim("one", "build")
        self.assertEqual(before, alias.read_bytes())
