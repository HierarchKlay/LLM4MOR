"""Reconnect within one logical model call. No network or real waiting."""
from contextlib import redirect_stdout
from email.utils import formatdate
from http.client import IncompleteRead
from io import BytesIO, StringIO
import json
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from llm_client import LLMClient, LLMRequestError
from mip_to_cp.generate import generate
from mip_to_cp.trace import read_trace


BASE = 'https://example.invalid/v1'
KEY = 'project-dummy-key'
PRIVATE = 'never-use-as-retry-reason'
CANDIDATE = (Path(__file__).resolve().parents[1] / 'example/mip_to_cp/optimality_only.json').read_text()


def body(data):
    return BytesIO(json.dumps(data).encode())


def http(status, content=PRIVATE, after=None):
    headers = {'Retry-After': after} if after is not None else {}
    return HTTPError(BASE, status, 'failure', headers, BytesIO(content.encode()))


def chat(text):
    return body({'choices': [{'message': {'content': text}}]})


class ReconnectionTests(unittest.TestCase):
    def setUp(self):
        for name in ['urllib.request.urlopen', 'time.sleep', 'random.uniform']:
            mock = patch('llm_client.' + name)
            setattr(self, name.split('.')[-1], mock.start())
            self.addCleanup(mock.stop)
        self.uniform.return_value = 1.0
        self.calls = {}
        self.client = LLMClient(BASE, KEY, 'test', retries=3)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name) / 'choice'
        self.target = self.case / 'C-structured'
        self.target.mkdir(parents=True)
        (self.target / 'model.mzn').write_text('solve minimize objective;')
        (self.target / 'instance.dzn').write_text('')
        self.attempt = self.target / 'llm/attempt-001'
        self.progress = StringIO()

    def model(self):
        with redirect_stdout(self.progress):
            return generate(self.target, client=self.client, summary={}, evidence={}, lookup=lambda _: {})

    def logs(self):
        text = (self.attempt / 'calls.json').read_text()
        for secret in (KEY, PRIVATE):
            self.assertNotIn(secret, text + self.progress.getvalue())
        return json.loads(text)['calls']

    def test_query_history_reused_and_retries_not_counted_as_repairs(self):
        self.urlopen.side_effect = [URLError(TimeoutError(PRIVATE)), chat('{"query":{"kind":"rows"}}'),
                                    http(503), BytesIO(b'{"bad":'), IncompleteRead(b'torn'), chat(CANDIDATE)]
        waiting = []
        self.sleep.side_effect = lambda _: waiting.append(self.logs()[-1]['status'])
        self.model()
        self.assertEqual(waiting, ['retrying'] * 4)
        requests = [args.args[0].data for args in self.urlopen.call_args_list]
        self.assertEqual(requests[:2], [requests[0]] * 2)
        self.assertEqual(requests[2:], [requests[2]] * 4)
        self.assertNotEqual(requests[0], requests[2])
        first, last = self.logs()
        self.assertEqual(first['retries'], [{'reason': 'timeout', 'wait_seconds': 2.0}])
        self.assertEqual(first['http_attempts'], 2)
        self.assertEqual(last['status'], 'ok')
        self.assertEqual(last['http_attempts'], 4)
        self.assertEqual(last['retry_count'], 3)
        self.assertEqual(last['retry_wait_seconds'], 14)
        self.assertEqual([r['reason'] for r in last['retries']], ['http_503', 'invalid_json', 'connection'])
        self.assertEqual(self.progress.getvalue().count('choice · C · LLM'), 4)
        (self.case / 'report.json').write_text('{"instance":"choice"}')
        trace = read_trace(self.case, 'choice', {'request': 2})
        self.assertEqual(trace['attempts'], [1])
        self.assertEqual(trace['requests'], [1, 2])
        for key in ('retry_count', 'retry_wait_seconds', 'retries', 'http_attempts'):
            self.assertEqual(trace['call'][key], last[key])

    def test_requests_stop_at_limit_and_redact_error_keys(self):
        self.urlopen.side_effect = [http(502, after='broken'), http(408), TimeoutError(),
                                    http(503, KEY + ' Bearer secondary-key')]
        with self.assertRaises(LLMRequestError) as err:
            self.model()
        self.assertNotIn(KEY, str(err.exception))
        self.assertNotIn('secondary-key', str(err.exception))
        call, = self.logs()
        self.assertEqual((call['error'], call['status']), ('HTTP 503', 'error'))
        self.assertEqual(call['http_attempts'], 4)
        self.assertEqual(call['retry_count'], 3)
        self.assertIsNone(call['reply_file'])
        self.assertEqual(self.sleep.call_count, 3)

    def test_retry_after_seconds_date_and_delay_cap_across_temperature_fallback(self):
        self.urlopen.side_effect = [http(400, 'temperature'), http(429, after='15'),
                                    http(503, after=formatdate(106, usegmt=True)), http(504, after='9999999'),
                                    chat('valid reply')]
        with patch('llm_client.time.time', return_value=100):
            self.assertEqual(self.client.chat([], record=self.calls), 'valid reply')
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [15, 6, 60])
        self.assertEqual(self.calls['retry_count'], 3)
        self.assertEqual(self.calls['http_attempts'], 5)
        for i, c in enumerate(self.urlopen.call_args_list):
            self.assertEqual('temperature' in json.loads(c.args[0].data), i == 0)

    def test_permanent_failures_do_not_reconnect(self):
        for failure in (http(400), http(401), http(403), http(404), http(422), http(429, 'insufficient_quota'),
                        http(503, 'x' * 550 + 'billing_hard_limit_reached'),
                        URLError(ssl.SSLCertVerificationError(PRIVATE)),
                        body({'error': {'type': 'server_error', 'code': 'invalid_api_key'}}),
                        body({'choices': [{'message': {'refusal': PRIVATE}}]})):
            with self.subTest(failure=failure):
                self.urlopen.side_effect = [failure]
                with self.assertRaises(LLMRequestError) as err:
                    self.client.chat([], record=self.calls)
                self.assertFalse(err.exception.retryable)
                self.assertEqual(self.calls['http_attempts'], 1)
                self.assertEqual(self.calls['retries'], [])
        self.sleep.assert_not_called()

    def test_legacy_default_and_explicit_zero_do_not_reconnect(self):
        for opts in ({}, {'retries': 0}):
            self.urlopen.side_effect = [http(503)]
            with self.assertRaises(LLMRequestError):
                LLMClient(BASE, KEY, 'test', **opts).chat([], record=self.calls)
            self.assertEqual(self.calls['http_attempts'], 1)
            self.assertEqual(self.calls['retry_count'], 0)
        self.sleep.assert_not_called()
        for invalid in (-1, 11, True, 1.5):
            with self.assertRaises(ValueError):
                LLMClient(BASE, KEY, 'test', retries=invalid)

    def test_responses_transient_error_and_incomplete_response(self):
        client = LLMClient(BASE, KEY, 'test', wire_api='responses', retries=2)
        self.urlopen.side_effect = [body({'status': 'failed', 'error': {'code': 'server_error'}}),
                                    URLError(ConnectionResetError()), body({'output_text': 'ok'}),
                                    body({'status': 'incomplete', 'output_text': 'partial'})]
        self.assertEqual(client.chat([], record=self.calls), 'ok')
        self.assertEqual(self.calls['retry_count'], 2)
        with self.assertRaises(LLMRequestError):
            client.chat([], record=self.calls)
        self.assertEqual(self.calls['retry_count'], 0)

    def test_compatible_gateway_error_envelopes_and_empty_text(self):
        self.urlopen.side_effect = [body({'error': {'type': 'api_error', 'message': PRIVATE}}),
                                    body({'error': 'api_timeout'}), chat('  '), chat('ok')]
        self.assertEqual(self.client.chat([], record=self.calls), 'ok')
        self.assertEqual([r['reason'] for r in self.calls['retries']], ['api_error', 'api_error', 'protocol'])
        self.assertNotIn(PRIVATE, json.dumps(self.calls))

    def test_malformed_model_output_is_left_for_model_repair(self):
        self.urlopen.return_value = chat('invalid candidate')
        with self.assertRaises(ValueError):
            self.model()
        call, = self.logs()
        self.assertEqual(call['status'], 'ok')
        self.assertEqual(call['retry_count'], 0)
        self.assertEqual((self.attempt / 'reply.txt').read_text(), 'invalid candidate')
        self.sleep.assert_not_called()

    def test_gateway_short_labels_and_permanent_override(self):
        self.urlopen.side_effect = [body({'error': 'API Error'}), body({'error': {'message': 'API Timeout'}}),
                                    chat('ok'), body({'error': {'type': 'api_error'}, 'code': 401})]
        self.assertEqual(self.client.chat([], record=self.calls), 'ok')
        self.assertEqual(self.calls['retry_count'], 2)
        with self.assertRaises(LLMRequestError):
            self.client.chat([], record=self.calls)
        self.assertEqual(self.calls['retry_count'], 0)


if __name__ == '__main__':
    unittest.main()
