"""Runtime checks use disposable Python children and simulated HTTPS responses."""
from io import BytesIO
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from auto_support import HARNESS

from autonomy import draft, runtime


CHECK = {"id": "lint", "kind": "check"}
DRAFT = {"id": "draft", "kind": "draft", "model": "test-model", "prompt": "--trust ; echo payload"}


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.script = self.root / ".harness/harness.py"
        self.script.parent.mkdir()

    def check(self, code, timeout=5):
        self.script.write_text(code, encoding="utf-8")
        return runtime.execute(self.root, CHECK, {}, timeout=timeout)

    def test_fixed_commands(self):
        stub = "import sys\nprint(' '.join(sys.argv[1:]))"
        self.assertEqual("check\n", self.check(stub))
        for task in ("task_01", "my-task"):
            job = {"id": "brief", "kind": "context", "task": task}
            self.assertEqual(f"context --budget 400 {task}\n",
                             runtime.execute(self.root, job, {}, timeout=5))

    def test_rejects_commands_paths_and_invalid_limits_before_launch(self):
        with patch.object(runtime.subprocess, "Popen") as popen:
            for job in (dict(CHECK, command="x"), dict(CHECK, kind="shell"),
                        dict(CHECK, prompt="x"), dict(CHECK, kind="report"),
                        dict(DRAFT, prompt=" "), dict(DRAFT, prompt="\u00e9" * 4097),
                        {k: v for k, v in DRAFT.items() if k != "model"},
                        *(dict(DRAFT, model=model) for model in
                          (None, True, "", "-flag", "../path", "has space", "a..b", "x" * 129)),
                        *(dict(CHECK, kind="context", task=key)
                          for key in ("--help", "../x", "con", "a;b", "", None))):
                with self.assertRaises(ValueError):
                    runtime.execute(self.root, job, {}, timeout=5, allow_agent=True)
            for limit in (None, -1, 0, True, float("nan"), float("inf"), 3601):
                with self.assertRaises(ValueError):
                    runtime.execute(self.root, CHECK, {}, timeout=limit)
            for permission in (False, 1, "true"):
                with self.assertRaisesRegex(ValueError, "authorization"):
                    runtime.execute(self.root, DRAFT, {}, timeout=5, allow_agent=permission)
            popen.assert_not_called()

    def test_report_preserves_declared_order_with_exact_input_set(self):
        job = dict(CHECK, kind="report", deps=["b", "a"])
        data = {"a": "one", "b": "two"}
        self.assertEqual("## b\ntwo\n## a\none\n",
                         runtime.execute(self.root, job, data, timeout=5))
        for invalid in ({"a": "one"}, dict(data, c="extra"), dict(data, a=" "),
                        dict(data, a="x" * runtime.MAX_BYTES)):
            with self.assertRaises(ValueError):
                runtime.execute(self.root, job, invalid, timeout=5)

    def test_known_failure_and_empty_output_do_not_reuse_prior_text(self):
        self.assertEqual("first\n", self.check("print('first')"))
        with self.assertRaisesRegex(RuntimeError, "exited 9: failed"):
            self.check("import sys\nprint('failed', file=sys.stderr)\nsys.exit(9)")
        with self.assertRaisesRegex(RuntimeError, "empty"):
            self.check("print()")

    def test_timeout_and_both_pipe_limits_require_reconciliation(self):
        with self.assertRaisesRegex(TimeoutError, "timed out"):
            self.check("import time\ntime.sleep(30)", timeout=0.1)
        for pipe in ("stdout", "stderr"):
            with self.assertRaisesRegex(TimeoutError, "output limit"):
                self.check(f"import sys\nsys.{pipe}.write('x' * {runtime.MAX_BYTES + 1})")
        self.assertEqual("next\n", self.check("print('next')"))

    def test_draft_requires_dedicated_key_before_launch(self):
        with patch.dict(os.environ, OPENAI_API_KEY="unrelated", PROJECT_HARNESS_API_KEY=""), \
                patch.object(runtime.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(ValueError, "PROJECT_HARNESS_API_KEY"):
                runtime.execute(self.root, DRAFT, {}, timeout=5, allow_agent=True)
            popen.assert_not_called()

    def child(self, output=b"draft text", code=0):
        child = Mock(stdout=BytesIO(output), stderr=BytesIO(b"private-key"), stdin=Mock(wraps=BytesIO()))
        child.stdin.__enter__ = Mock()
        child.stdin.__exit__ = Mock(return_value=False)
        child.wait.return_value = code
        return child

    @patch.dict(os.environ, PROJECT_HARNESS_API_KEY="private-key", OPENAI_API_KEY="unrelated")
    def test_draft_isolated_child_with_stdin_control(self):
        child = self.child()
        with patch.object(runtime.subprocess, "Popen", return_value=child) as popen:
            text = runtime.execute(self.root, dict(DRAFT, deps=["a"]), {"a": "evidence A"},
                                   timeout=5, allow_agent=True)
        self.assertEqual("draft text", text)
        self.assertEqual([sys.executable, "-I", "-B", draft.__file__], popen.call_args.args[0])
        options = popen.call_args.kwargs
        self.assertIs(False, options["shell"])
        self.assertEqual(getattr(runtime.subprocess, "CREATE_NO_WINDOW", 0), options["creationflags"])
        self.assertEqual(self.root, options["cwd"])
        self.assertNotIn("OPENAI_API_KEY", options["env"])
        self.assertEqual("private-key", options["env"]["PROJECT_HARNESS_API_KEY"])
        control = json.loads(child.stdin.write.call_args.args[0])
        self.assertEqual({"model": "test-model", "timeout": 5,
                          "input": DRAFT["prompt"] + "\n\nDependency text\n## a\nevidence A\n"}, control)

    @patch.dict(os.environ, PROJECT_HARNESS_API_KEY="private-key")
    def test_child_interruption_or_bad_output_requires_reconciliation(self):
        for child in (self.child(code=1), self.child(b""), self.child(b"private-key"), self.child(b"\xff")):
            with patch.object(runtime.subprocess, "Popen", return_value=child):
                with self.assertRaisesRegex(TimeoutError, "reconcile") as error:
                    runtime.execute(self.root, DRAFT, {}, timeout=5, allow_agent=True)
                self.assertNotIn("private-key", str(error.exception))


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(draft, "HTTPSConnection"))
        self.connection = self.connect.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.response.length = 0
        self.message = dict(type="message", role="assistant", status="completed",
                            content=[dict(type="output_text", text="draft text")])
        self.control = dict(model="test-model", input="private prompt", timeout=7)
        self.enterContext(patch.dict(os.environ, PROJECT_HARNESS_API_KEY="private-key"))

    def run_child(self, result):
        self.response.read.return_value = json.dumps(result).encode()
        stdin = Mock(buffer=BytesIO(json.dumps(self.control).encode()))
        stdout = Mock(buffer=BytesIO())
        with patch.object(sys, "stdin", stdin), patch.object(sys, "stdout", stdout):
            return draft.main(), stdout.buffer.getvalue()

    def test_one_fixed_post_returns_only_completed_assistant_text(self):
        result = dict(status="completed", output=[dict(type="reasoning", summary="internal"), self.message])
        self.assertEqual((0, b"draft text"), self.run_child(result))
        self.connect.assert_called_once_with("api.openai.com", timeout=7)
        self.connection.request.assert_called_once()
        method, path, body, headers = self.connection.request.call_args.args
        self.assertEqual(("POST", "/v1/responses"), (method, path))
        self.assertEqual("Bearer private-key", headers["Authorization"])
        self.assertNotIn(b"private-key", body)
        body = json.loads(body)
        self.assertEqual("test-model", body["model"])
        self.assertEqual("private prompt", body["input"])
        self.assertEqual([], body["tools"])
        self.assertEqual("none", body["tool_choice"])
        self.assertIs(False, body["store"])
        self.assertEqual(1024, body["max_output_tokens"])
        self.response.read.assert_called_once_with(draft.MAX_RESPONSE + 1)
        self.connection.close.assert_called_once()

    def test_no_redirect_retry_or_partial_output(self):
        good = dict(status="completed", output=[self.message])
        for status in (301, 307, 429, 500):
            self.response.status = status
            self.assertEqual((1, b""), self.run_child(good))
        self.assertEqual(4, self.connection.request.call_count)
        self.response.read.assert_not_called()
        self.response.status = 200
        for invalid in (dict(good, status="incomplete"), dict(good, output=[]),
                        dict(good, output=[self.message, dict(type="function_call")]),
                        dict(good, output=[dict(self.message, status="incomplete")]),
                        dict(good, output=[dict(self.message, content=[dict(type="refusal")])]),
                        dict(good, output=[dict(self.message, content=[dict(type="output_text", text="private-key")])])):
            self.assertEqual((1, b""), self.run_child(invalid))
        self.response.read.side_effect = TimeoutError("private-key")
        self.assertEqual((1, b""), self.run_child(good))
