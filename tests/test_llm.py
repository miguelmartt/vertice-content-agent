"""Claude Code: qué se le pasa, qué se acepta como respuesta y qué fallos merecen otro intento."""

import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from vca.db import DB
from vca.llm import LLM, LLMError, seconds_to_tomorrow


class FakeProc:
    def __init__(self, stdout, returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


class LLMTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vca-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.db = DB(self.tmp / "t.sqlite3")
        self.addCleanup(self.db.close)
        self.db.init()
        self.calls = []

    def llm(self, result, max_calls=5):
        def runner(cmd, **kwargs):
            self.calls.append((cmd, kwargs))
            if isinstance(result, Exception):
                raise result
            return result
        return LLM("claude", self.tmp / "sandbox", self.db, "Europe/Madrid", max_calls, 60, runner=runner)

    def test_structured_output_and_flags(self):
        out = {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"n": 4},
               "total_cost_usd": 0.01}
        result = self.llm(FakeProc(json.dumps(out))).run("t", "sistema", "hola", {"type": "object"}, "sonnet")
        self.assertEqual(result, {"n": 4})
        cmd, kwargs = self.calls[0]
        self.assertIn("--tools", cmd)
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", cmd)
        self.assertNotIn("--bare", cmd)  # --bare ignora la suscripción (OAuth)
        self.assertEqual(kwargs["input"], "hola")
        self.assertEqual(self.db.query("SELECT ok, cost_usd FROM llm_calls"), [{"ok": 1, "cost_usd": 0.01}])

    def test_falls_back_to_result_json(self):
        out = {"subtype": "success", "result": '{"n": 5}'}
        self.assertEqual(self.llm(FakeProc(json.dumps(out))).run("t", "s", "p", {}, "m"), {"n": 5})

    def test_error_is_logged(self):
        out = {"subtype": "error_max_turns", "is_error": True, "result": "límite"}
        with self.assertRaises(LLMError):
            self.llm(FakeProc(json.dumps(out), returncode=1)).run("t", "s", "p", {}, "m")
        self.assertEqual(self.db.query("SELECT ok FROM llm_calls")[0]["ok"], 0)

    def failure(self, result, **kwargs):
        with self.assertRaises(LLMError) as caught:
            self.llm(result, **kwargs).run("t", "s", "p", {}, "m")
        return caught.exception

    def test_timeout_is_worth_another_try(self):
        self.assertTrue(self.failure(subprocess.TimeoutExpired("claude", 60)).transient)

    def test_missing_binary_is_not(self):
        error = self.failure(FileNotFoundError())
        self.assertFalse(error.transient)
        self.assertIn("No encuentro el binario", str(error))

    def test_which_failures_are_worth_another_try(self):
        def failed(text):
            return FakeProc(json.dumps({"subtype": "error", "is_error": True, "result": text}), returncode=1)

        for text in ("API Error: 529 overloaded_error", "Connection error.", "getaddrinfo ENOTFOUND api.anthropic.com"):
            self.assertTrue(self.failure(failed(text), max_calls=50).transient, text)
        for text in ("You've hit your weekly limit", "Claude AI usage limit reached|1761998400"):
            error = self.failure(failed(text), max_calls=50)
            self.assertEqual((error.transient, error.retry_after), (True, 3600), text)
        for text in ("Invalid API key · Please run /login", "There's an issue with the selected model (x)"):
            self.assertFalse(self.failure(failed(text), max_calls=50).transient, text)

    def test_answer_without_json_is_retried(self):
        self.assertTrue(self.failure(FakeProc(json.dumps({"subtype": "success", "result": "Claro, aquí tienes…"}))).transient)
        self.assertIn("ha fallado", str(self.failure(FakeProc("esto no es JSON", returncode=1, stderr="algo raro"))))

    def test_error_does_not_leak_the_token(self):
        error = self.failure(FakeProc("", returncode=1, stderr="bad token sk-ant-oat01-secreto"))
        self.assertNotIn("secreto", str(error))
        self.assertNotIn("secreto", self.db.query("SELECT error FROM llm_calls")[0]["error"])

    def test_daily_cap_waits_until_tomorrow(self):
        llm = self.llm(FakeProc(json.dumps({"subtype": "success", "structured_output": {}})), max_calls=1)
        llm.run("t", "s", "p", {}, "m")
        with self.assertRaises(LLMError) as caught:
            llm.run("t", "s", "p", {}, "m")
        self.assertTrue(caught.exception.transient)
        self.assertGreater(caught.exception.retry_after, 0)
        self.assertEqual(len(self.calls), 1)

    def test_seconds_to_tomorrow(self):
        self.assertEqual(seconds_to_tomorrow(datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc)), 3660)


if __name__ == "__main__":
    unittest.main()
