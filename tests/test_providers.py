"""Offline provider and local command contracts for the installed harness."""
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from auto_support import HARNESS
from autonomy import draft, runtime


JOB = dict(kind="draft", model="example-1", prompt="Draft \u00e9", provider="anthropic")
MESSAGE = dict(type="message", role="assistant", stop_reason="end_turn",
               content=[dict(type="text", text="my "), dict(type="text", text="draft")])
OPENAI = dict(status="completed", output=[
    dict(type="message", role="assistant", status="completed",
         content=[dict(type="output_text", text="my draft")])])


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, PROJECT_HARNESS_API_KEY="openai-secret",
                                     PROJECT_HARNESS_ANTHROPIC_API_KEY="anthropic-secret",
                                     OPENAI_API_KEY="other", ANTHROPIC_API_KEY="other"))
        self.connect = self.enterContext(patch.object(draft, "HTTPSConnection"))
        self.connection = self.connect.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.response.length = 0

    def child(self, result, **fields):
        control = dict(model=JOB["model"], input="private prompt", provider="anthropic", timeout=7)
        control.update(fields)
        self.response.read.return_value = json.dumps(result).encode()
        stdin = Mock(buffer=BytesIO(json.dumps(control).encode()))
        stdout, stderr = Mock(buffer=BytesIO()), Mock(buffer=BytesIO())
        with patch.object(sys, "stdin", stdin), patch.object(sys, "stdout", stdout), \
                patch.object(sys, "stderr", stderr):
            return draft.main(), stdout.buffer.getvalue(), stderr.buffer.getvalue()

    def execute(self, response, job=JOB, inputs=None):
        code, out, err = response
        child = Mock(stdout=BytesIO(out), stderr=BytesIO(err), stdin=Mock())
        child.stdin.__enter__ = Mock()
        child.stdin.__exit__ = Mock(return_value=False)
        child.wait.return_value = code
        with patch.object(runtime.subprocess, "Popen", return_value=child) as popen:
            text = runtime.execute(self.root, job, inputs or {}, timeout=7, allow_agent=True)
        self.env = popen.call_args.kwargs["env"]
        self.control = json.loads(child.stdin.write.call_args.args[0])
        return text

    def test_anthropic_fixed_request_isolated_key_and_separate_usage(self):
        usage = dict(input_tokens=10, output_tokens=5, cache_creation_input_tokens=4,
                     cache_read_input_tokens=8, private="anthropic-secret")
        response = self.child(dict(MESSAGE, usage=usage), max_output_tokens=30)
        self.assertEqual((0, b"my draft"), response[:2])
        self.assertNotIn(b"anthropic-secret", response[2])
        self.connect.assert_called_once_with("api.anthropic.com", timeout=7)
        self.connection.request.assert_called_once()
        method, path, body, headers = self.connection.request.call_args.args
        self.assertEqual(("POST", "/v1/messages"), (method, path))
        self.assertEqual({"x-api-key": "anthropic-secret", "anthropic-version": "2023-06-01",
                          "Content-Type": "application/json"}, headers)
        self.assertEqual(dict(model=JOB["model"], system=draft.INSTRUCTIONS, max_tokens=30,
                              messages=[dict(role="user", content="private prompt")]), json.loads(body))
        self.connection.close.assert_called_once()

        prompt = JOB["prompt"] + "\n\nDependency text\n## data\nfacts\n"
        size = len(prompt.encode())
        job = dict(JOB, deps=["data"], max_output_tokens=30, max_context_bytes=size)
        text = self.execute(response, job, {"data": "facts"})
        self.assertIsInstance(text, str)
        self.assertEqual('"my draft"', json.dumps(text))
        self.assertEqual(dict(provider="anthropic", model=JOB["model"], input_tokens=10, output_tokens=5,
                              cache_read_tokens=8, cache_write_tokens=4, total_tokens=27,
                              context_bytes=size), text.usage)
        self.assertEqual({"PROJECT_HARNESS_ANTHROPIC_API_KEY"}, self.env.keys() - {"SYSTEMROOT"})
        self.assertEqual(dict(model=JOB["model"], provider="anthropic", input=prompt, timeout=7,
                              max_output_tokens=30), self.control)
        with patch.object(runtime.subprocess, "Popen") as popen, self.assertRaises(ValueError):
            runtime.execute(self.root, dict(job, max_context_bytes=size - 1), {"data": "facts"},
                            timeout=7, allow_agent=True)
        popen.assert_not_called()

    def test_openai_usage_subtracts_both_cache_categories(self):
        usage = dict(input_tokens=22, output_tokens=5,
                     input_tokens_details=dict(cached_tokens=8, cache_write_tokens=4))
        response = self.child(dict(OPENAI, usage=usage), provider="openai", max_output_tokens=20)
        self.assertEqual(20, json.loads(self.connection.request.call_args.args[2])["max_output_tokens"])
        text = self.execute(response, dict(JOB, provider="openai", max_output_tokens=20))
        self.assertEqual({"PROJECT_HARNESS_API_KEY"}, self.env.keys() - {"SYSTEMROOT"})
        self.assertEqual((10, 5, 8, 4, 27), tuple(text.usage[name] for name in draft.TOKEN_FIELDS))
        self.assertEqual("openai", text.usage["provider"])

    def test_missing_or_invalid_usage_stays_unknown(self):
        for usage in (None, [], dict(input_tokens=True, output_tokens=-1,
                                    cache_creation_input_tokens=0.5, cache_read_input_tokens="5")):
            response = self.child(dict(MESSAGE, usage=usage))
            text = self.execute(response)
            self.assertTrue(all(text.usage[name] is None for name in draft.TOKEN_FIELDS))
        for details in (None, {"cached_tokens": 1}, {"cached_tokens": 42, "cache_write_tokens": 0}):
            usage = dict(input_tokens=10, output_tokens=1, input_tokens_details=details)
            response = self.child(dict(OPENAI, usage=usage), provider="openai")
            text = self.execute(response, dict(JOB, provider="openai"))
            self.assertEqual(11, text.usage["total_tokens"])
            self.assertIsNone(text.usage["input_tokens"])
            self.assertIsNone(text.usage["cache_write_tokens"])

    def test_unsafe_output_fails_silently_without_retry(self):
        for field in (dict(type="error"), dict(role="user"), dict(error="private prompt"),
                      *(dict(stop_reason=reason) for reason in
                        ("max_tokens", "refusal", "tool_use", "pause_turn", "stop_sequence", None)),
                      dict(content=[*MESSAGE["content"], dict(type="tool_use")]),
                      dict(content=[dict(type="text", text="anthropic-secret")])):
            self.assertEqual((1, b"", b""), self.child(dict(MESSAGE, **field)))
        self.connection.request.reset_mock()
        self.response.status = 307
        self.assertEqual((1, b"", b""), self.child(MESSAGE))
        self.connection.request.assert_called_once()
        self.response.status = 200
        self.response.length = 1
        self.assertEqual((1, b"", b""), self.child(MESSAGE))
        with self.assertRaisesRegex(TimeoutError, "reconcile"):
            self.execute((0, b"openai-secret", b""))

    def test_no_key_fallback_even_with_both_sdk_variables(self):
        with patch.object(runtime.subprocess, "Popen") as popen:
            for provider, name in draft.KEYS.items():
                with patch.dict(os.environ, {name: ""}):
                    with self.assertRaisesRegex(ValueError, name):
                        runtime.execute(self.root, dict(JOB, provider=provider), {}, timeout=7, allow_agent=True)
                    self.assertEqual((1, b"", b""), self.child(MESSAGE, provider=provider))
            popen.assert_not_called()
            self.connect.assert_not_called()

    def test_invalid_or_unapproved_jobs_do_not_launch(self):
        with patch.object(runtime.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(ValueError, "authorization"):
                runtime.execute(self.root, JOB, {}, timeout=7)
            for key, values in (("provider", [None, False, [], "local", "OpenAI"]),
                                ("max_output_tokens", [0, True, 1025, "1"]),
                                ("max_context_bytes", [0, True, 65537, 20.5]),
                                ("prompt", ["openai-secret", "anthropic-secret"]),
                                ("url", ["http://localhost"])):
                for value in values:
                    with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                        runtime.execute(self.root, dict(JOB, **{key: value}), {}, timeout=7, allow_agent=True)
            popen.assert_not_called()

    def test_gate_and_scoped_context_are_fixed_local_commands(self):
        script = self.root / ".harness/harness.py"
        script.parent.mkdir()
        script.write_text("import os, sys\n"
                          "assert 'PROJECT_HARNESS_API_KEY' not in os.environ\n"
                          "assert 'PROJECT_HARNESS_ANTHROPIC_API_KEY' not in os.environ\n"
                          "print(' '.join(sys.argv[1:]))\n", encoding="utf-8")
        gate = dict(kind="gate", task="demo")
        context = dict(kind="context", task="demo", budget=100, role="ph-builder")
        self.assertEqual("gate verify demo\n", runtime.execute(self.root, gate, {}, timeout=7))
        self.assertEqual("context --budget 100 --role ph-builder demo\n",
                         runtime.execute(self.root, context, {}, timeout=7))
        for job in (dict(gate, task="../demo"), dict(gate, role="ph_builder"), dict(gate, action="pass"),
                    dict(context, budget=99), dict(context, budget=1001), dict(context, budget=True),
                    dict(context, role="--help"), dict(context, role=None)):
            with self.assertRaises(ValueError):
                runtime.validate_job(job)
