"""Native OpenAI protocol checks. All outgoing HTTP calls are intercepted."""
from http.client import IncompleteRead
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler

from llm_client import LLMClient, LLMHTTPError, LLMRequestError, api_key_for, is_openai_url
from mip_to_cp.generate import generate

BASE = 'https://api.openai.com/v1'
MESSAGES = [{'role': 'user', 'content': 'Return JSON.'}]


def reply(data):
    return BytesIO(json.dumps(data).encode())


def response(text):
    return reply({'id': 'resp_test', 'status': 'completed', 'output': [
        {'type': 'reasoning', 'summary': [{'type': 'summary_text', 'text': 'excluded'}]},
        {'type': 'message', 'phase': 'commentary',
         'content': [{'type': 'output_text', 'text': 'working'}]},
        {'type': 'message', 'phase': 'final_answer', 'content': [
            {'type': 'output_text', 'text': text[:4]}, {'type': 'output_text', 'text': text[4:]}]}]})


class NativeOpenAITests(unittest.TestCase):
    def setUp(self):
        mock = patch('llm_client.urllib.request.urlopen')
        self.open = mock.start()
        self.addCleanup(mock.stop)
        self.client = LLMClient(BASE + '/', 'test-key', 'gpt-5.4-mini', wire_api='responses', json_mode=True)

    def test_stateless_native_requests_carry_only_this_lookup_history(self):
        model = 'array[1..1] of var 0..1: x; var int: objective = sum(x); solve minimize objective;'
        candidate = json.dumps(dict(model=model, justification='unchanged', mapping='identity'))
        self.open.side_effect = [response('{"query":{"kind":"rows"}}'), response(candidate), response(candidate)]
        with tempfile.TemporaryDirectory() as tmp:
            for name in ['first', 'second']:
                path = Path(tmp) / name
                path.mkdir()
                (path / 'model.mzn').write_text(model)
                (path / 'instance.dzn').write_text('')
                result = generate(path, client=self.client, summary={}, evidence={},
                                  lookup=lambda _: {'entries': ['first-only']})
                self.assertEqual(result['mapping'], 'identity')
            for record in Path(tmp).rglob('*.json'):
                self.assertNotIn('test-key', record.read_text())
        inputs = []
        for call in self.open.call_args_list:
            request = call.args[0]
            self.assertEqual(request.full_url, BASE + '/responses')
            self.assertEqual(request.get_header('Authorization'), 'Bearer test-key')
            data = json.loads(request.data)
            self.assertFalse(data['store'])
            self.assertFalse(data['stream'])
            self.assertNotIn('temperature', data)
            self.assertNotIn('previous_response_id', data)
            self.assertNotIn('conversation', data)
            self.assertEqual(data['text'], {'format': {'type': 'json_object'}})
            inputs.append(data['input'])
        self.assertEqual([m['role'] for m in inputs[1]], ['system', 'user', 'assistant', 'user'])
        self.assertIn('first-only', inputs[1][-1]['content'])
        self.assertEqual(inputs[0], inputs[2])

    def test_native_text_and_legacy_compatible_chat(self):
        self.open.return_value = reply({'output_text': 'plain text'})
        client = LLMClient(BASE, 'test-key', 'gpt-5', wire_api='responses')
        self.assertEqual(client.chat(MESSAGES, max_tokens=200, reasoning_effort='low'), 'plain text')
        body = json.loads(self.open.call_args.args[0].data)
        self.assertNotIn('text', body)
        self.assertEqual(body['max_output_tokens'], 200)
        self.assertEqual(body['reasoning'], {'effort': 'low'})
        for base in (BASE, 'http://localhost:8000/v1'):
            self.open.return_value = reply({'choices': [{'message': {'content': '{}'}}]})
            client = LLMClient(base, 'test-key', 'gpt-5.4-mini', json_mode=True)
            self.assertEqual(client.chat(MESSAGES, temperature=0, max_tokens=200), '{}')
            request = self.open.call_args.args[0]
            self.assertEqual(request.full_url, base + '/chat/completions')
            body = json.loads(request.data)
            if base == BASE:
                self.assertFalse(body['store'])
                self.assertEqual(body['max_completion_tokens'], 200)
                self.assertEqual(body['response_format']['type'], 'json_object')
            else:
                self.assertEqual(body, dict(model='gpt-5.4-mini', messages=MESSAGES, temperature=0, max_tokens=200))

    def test_reject_incomplete_refused_or_empty_outputs(self):
        for data, retry in [
            ({'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'},
              'output_text': 'partial'}, False),
            ({'status': 'failed', 'error': {'message': 'private'}}, False),
            ({'output': [{'type': 'message', 'content': [{'type': 'refusal', 'refusal': 'private'}]}]}, False),
            ({'output': [{'type': 'reasoning', 'summary': 'private'}]}, True),
            ({'output': [{'type': 'message', 'content': None}]}, True),
        ]:
            with self.subTest(reply=data):
                self.open.return_value = reply(data)
                with self.assertRaises(LLMRequestError) as raised:
                    self.client.chat(MESSAGES)
                self.assertEqual(raised.exception.retryable, retry)
                self.assertNotIn('private', str(raised.exception))

    def test_api_key_selection_and_redirects(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'native', 'LLM_API_KEY': 'custom'}, clear=True):
            self.assertEqual(api_key_for(BASE + '/'), 'native')
            for endpoint in ('http://api.openai.com/v1', 'https://api.openai.com.example.org/v1',
                             'https://api.openai.com@myhost/v1', 'https://127.0.0.1/v1'):
                self.assertFalse(is_openai_url(endpoint))
                self.assertEqual(api_key_for(endpoint), 'custom')
            del os.environ['OPENAI_API_KEY']
            self.assertFalse(api_key_for(BASE))
            os.environ['LLM_BASE_URL'] = BASE
            self.assertEqual(api_key_for(BASE), 'custom')
        self.open.return_value = response('{}')
        self.client.chat(MESSAGES)
        sent = self.open.call_args.args[0]
        redirected = HTTPRedirectHandler().redirect_request(sent, None, 302, 'Redirect', {},
                                                             'https://example.org/next')
        self.assertFalse(redirected.has_header('Authorization'))

    def test_authentication_failure_does_not_leak_keys(self):
        with self.assertRaisesRegex(LLMRequestError, 'OPENAI_API_KEY'):
            LLMClient(BASE, '', 'gpt-5').chat(MESSAGES)
        self.open.assert_not_called()
        for code, body, retry in [(401, b'test-key', False), (400, b'test-key sk-abc***xyz', False),
                                  (429, b'insufficient_quota', False), (429, b'rate_limit_exceeded', True)]:
            self.open.side_effect = HTTPError(BASE, code, 'Request failed', {}, BytesIO(body))
            with self.assertRaises(LLMHTTPError) as raised:
                self.client.chat(MESSAGES)
            self.assertNotIn('test-key', str(raised.exception))
            self.assertNotIn('sk-abc', str(raised.exception))
            self.assertEqual(raised.exception.retryable, retry)

    def test_truncated_replies_are_labeled_as_request_errors(self):
        self.open.side_effect = [IncompleteRead(b'partial'), BytesIO(b'\xff')]
        for _ in range(2):
            with self.assertRaises(LLMRequestError) as raised:
                self.client.chat(MESSAGES)
            self.assertTrue(raised.exception.retryable)


if __name__ == '__main__':
    unittest.main()
