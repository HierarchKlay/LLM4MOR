"""Request-level telemetry tests. All HTTP calls are intercepted."""
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from llm_client import LLMClient, LLMRequestError
from mip_to_cp.generate import generate


BASE = "https://api.openai.com/v1"
MODEL = "array[1..1] of var 0..1: x; var int: objective = sum(x); solve minimize objective;"
REPLY = json.dumps({"model": MODEL, "mapping": "identity", "justification": "No changed rows."})
PRIVATE = "never-archive-this"
KEY = "project-test-key"


def stream(value):
    return BytesIO(json.dumps(value).encode())


def responses(text=REPLY, **extra):
    return stream({"status": "completed", "model": "model-snapshot", "output": [
        {"type": "reasoning", "encrypted_content": PRIVATE, "content": [PRIVATE],
         "summary": [{"type": "summary_text", "text": "First paragraph."},
                     {"type": "hidden", "text": PRIVATE},
                     {"type": "summary_text", "text": "Second paragraph. " + KEY}]},
        {"type": "message", "content": [{"type": "output_text", "text": text}]}
    ], **extra})


class CallLogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "model.mzn").write_text(MODEL)
        (self.root / "instance.dzn").write_text("")
        mock = patch("llm_client.urllib.request.urlopen")
        self.open = mock.start()
        self.addCleanup(mock.stop)

    def run_client(self, client, **kwargs):
        return generate(self.root, client=client, summary={}, evidence={}, **kwargs)

    def read_calls(self, attempt=1):
        folder = self.root / f"llm/attempt-{attempt:03d}"
        text = (folder / "calls.json").read_text()
        self.assertNotIn(PRIVATE, text)
        self.assertNotIn(KEY, text)
        log = json.loads(text)
        self.assertEqual(log["schema_version"], 1)
        for call in log["calls"]:
            self.assertTrue((folder / call["prompt_file"]).is_file())
            if call["reply_file"]:
                self.assertTrue((folder / call["reply_file"]).is_file())
        return log["calls"]

    def test_separate_lookups_and_repair_with_public_summaries(self):
        client = LLMClient(BASE, KEY, "gpt-5.4-mini", wire_api="responses",
                           reasoning_effort="low", reasoning_summary=True)
        usage = dict(input_tokens=140, output_tokens=250, total_tokens=390,
                     input_tokens_details={"cached_tokens": 90},
                     output_tokens_details={"reasoning_tokens": 60}, extra=PRIVATE)
        self.open.side_effect = [responses('{"query":{"kind":"rows"}}', usage=usage),
                                 responses(), responses()]
        with patch("mip_to_cp.generate.time.monotonic", side_effect=[0, 1.25, 4, 4.5, 5, 8]):
            self.run_client(client, lookup=lambda _: {"row": 1})
            self.run_client(client, feedback="Recheck the mapping.")
        first, second = self.read_calls()
        repair, = self.read_calls(2)
        self.assertEqual([r["seconds"] for r in (first, second, repair)], [1.25, 0.5, 3])
        self.assertEqual([r["call"] for r in (first, second, repair)], [1, 2, 1])
        self.assertEqual(first["reply_file"], "query-1.txt")
        self.assertEqual(second["prompt_file"], "prompt-2.json")
        self.assertEqual(second["reply_file"], "reply.txt")
        self.assertEqual(first["wire_api"], "responses")
        self.assertEqual(first["model"], "model-snapshot")
        self.assertEqual(first["reasoning_effort"], "low")
        self.assertTrue(first["summary_requested"])
        self.assertEqual(first["reasoning_summary"], "First paragraph.\n\nSecond paragraph. [redacted]")
        self.assertEqual(first["usage"], dict(input_tokens=140, output_tokens=250, total_tokens=390,
                                             cached_tokens=90, reasoning_tokens=60))
        self.assertTrue(all(v is None for v in second["usage"].values()))
        for sent in self.open.call_args_list:
            data = json.loads(sent.args[0].data)
            self.assertEqual(data["reasoning"], {"effort": "low", "summary": "auto"})
            self.assertNotIn("First paragraph.", json.dumps(data))
            self.assertNotIn(PRIVATE, json.dumps(data))

    def test_no_summary_by_default_and_no_effort_override(self):
        self.open.side_effect = [responses(), responses()]
        for enabled in (False, True):
            client = LLMClient(BASE, KEY, "gpt-5.4-mini", wire_api="responses", reasoning_summary=enabled)
            self.run_client(client)
            request = json.loads(self.open.call_args.args[0].data)
            call, = self.read_calls(1 + int(enabled))
            if enabled:
                self.assertEqual(request["reasoning"], {"summary": "auto"})
                self.assertTrue(call["reasoning_summary"])
            else:
                self.assertNotIn("reasoning", request)
                self.assertIsNone(call["reasoning_summary"])
            self.assertIsNone(call["reasoning_effort"])

    def test_chat_usage_keeps_zero_and_counts_transport_retry(self):
        client = LLMClient("http://localhost:8000/v1", KEY, "internal", reasoning_effort="medium")
        response = stream({"choices": [{"message": {"content": REPLY, "reasoning_content": PRIVATE}}],
                           "usage": {"prompt_tokens": 80, "completion_tokens": 11,
                                     "prompt_tokens_details": {"cached_tokens": 0},
                                     "completion_tokens_details": {"reasoning_tokens": 3}}})
        self.open.side_effect = [HTTPError(BASE, 400, "bad", {}, BytesIO(b"temperature")), response]
        self.run_client(client)
        call, = self.read_calls()
        self.assertEqual(call["http_attempts"], 2)
        self.assertEqual(call["model"], "internal")
        self.assertEqual(call["usage"], dict(input_tokens=80, output_tokens=11, total_tokens=None,
                                             cached_tokens=0, reasoning_tokens=3))
        self.assertEqual(json.loads(self.open.call_args.args[0].data)["reasoning_effort"], "medium")
        self.assertIsNone(call["reasoning_summary"])
        with self.assertRaises(ValueError):
            LLMClient(BASE, KEY, "other", wire_api="chat", reasoning_summary=True)

    def test_http_error_preserves_previous_call_and_never_logs_body(self):
        client = LLMClient(BASE, KEY, "gpt-5.4-mini", wire_api="responses")
        self.open.side_effect = [responses('{"query":{"kind":"columns"}}'),
                                 HTTPError(BASE, 429, "denied", {}, BytesIO(PRIVATE.encode()))]
        with self.assertRaises(LLMRequestError):
            self.run_client(client, lookup=lambda _: {})
        first, failure = self.read_calls()
        self.assertEqual(first["status"], "ok")
        self.assertEqual(failure["status"], "error")
        self.assertEqual(failure["error"], "HTTP 429")
        self.assertIsNone(failure["reply_file"])
        self.assertTrue(all(v is None for v in failure["usage"].values()))

    def test_incomplete_response_keeps_only_valid_counts(self):
        self.open.return_value = responses(status="incomplete", usage={
            "input_tokens": True, "output_tokens": -1, "total_tokens": 32,
            "output_tokens_details": {"reasoning_tokens": 12}})
        with self.assertRaises(LLMRequestError):
            self.run_client(LLMClient(BASE, KEY, "gpt-5.4-mini", wire_api="responses"))
        call, = self.read_calls()
        self.assertEqual(call["status"], "error")
        self.assertEqual(call["usage"], dict(input_tokens=None, output_tokens=None, total_tokens=32,
                                             cached_tokens=None, reasoning_tokens=12))

    def test_text_only_client_and_invalid_candidate(self):
        class Stub:
            def chat(self, messages, temperature):
                return "invalid JSON"
        with self.assertRaises(ValueError):
            self.run_client(Stub())
        call, = self.read_calls()
        self.assertEqual(call["status"], "ok")  # output validation is separate from API success
        self.assertEqual(call["reply_file"], "reply.txt")
        self.assertTrue(all(v is None for v in call["usage"].values()))
        self.assertIsNone(call["http_attempts"])


if __name__ == "__main__":
    unittest.main()
