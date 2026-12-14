"""Only loopback simulation; an API key is never required."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import Request, urlopen

from mip_to_cp.web import Dashboard, make_server

SECRET = 'private-party-key'
MODEL = 'internal-model-name'
PRIVATE = 'private-detail-do-not-copy'
PATH = '/confidential/tenant/v1'
VALID = {'choices': [{'message': {'content': '{"ok":true}'}}]}


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.app = Dashboard(self.repo)
        self.calls = []
        self.replies = []
        self.addCleanup(self.check_empty)
        case = self

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                case.calls.append((self.path, self.headers.get('Authorization'),
                                   json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                status, media, data = case.replies.pop(0)
                if not isinstance(data, bytes):
                    data = json.dumps(data).encode()
                self.send_response(status)
                self.send_header('Content-Type', media + '; charset=utf-8')
                self.send_header('Set-Cookie', 'session=' + PRIVATE)
                if status == 302:
                    self.send_header('Location', PATH + '/login/' + PRIVATE)
                size = len(data) + (12 if media == 'application/truncated' else 0)
                self.send_header('Content-Length', str(size))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self.endpoint = self.serve(ThreadingHTTPServer(('127.0.0.1', 0), Provider)) + PATH
        self.params = dict(base_url=self.endpoint, llm_model=MODEL, api_key=SECRET,
                           wire_api='chat', llm_timeout=180)

    def check_empty(self):
        self.assertEqual([p for p in (self.repo / 'runs').rglob('*') if p.is_file()], [])

    def serve(self, server):
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def check(self, result, code):
        self.assertEqual(result['code'], code, result)
        self.assertIn(code, result['report'])
        for private in (MODEL, SECRET, PATH, PRIVATE, '127.0.0.1'):
            self.assertNotIn(private, json.dumps(result, ensure_ascii=False))

    def test_real_dashboard_and_responses(self):
        url = self.serve(make_server(0, self.repo)) + '/api/connection-test'
        params = dict(self.params, wire_api='responses', reasoning_effort='medium', reasoning_summary=True,
                      names=[PRIVATE], models=PRIVATE)
        self.replies.append((200, 'application/json', {'output': [
            {'type': 'reasoning', 'summary': [{'type': 'summary_text', 'text': PRIVATE}]},
            {'type': 'message', 'content': [{'type': 'output_text', 'text': '{"ok": true}'}]}]}))
        request = Request(url, data=json.dumps(params).encode(), headers={'Content-Type': 'application/json'})
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            result = json.load(response)
        self.check(result, 'ok')
        path, auth, body = self.calls[0]
        self.assertEqual(path, PATH + '/responses')
        self.assertEqual(auth, 'Bearer ' + SECRET)
        self.assertFalse(body['stream'])
        self.assertEqual(body['reasoning'], {'effort': 'medium', 'summary': 'auto'})
        self.assertNotIn(PRIVATE, json.dumps(body))
        self.assertEqual(len(self.calls), 1)

    def test_html_stream_empty_encoding_shapes_and_content(self):
        for code, media, data in [
                ('html', 'text/html', b'<!doctype html><body>private-detail-do-not-copy</body>'),
                ('sse', 'text/event-stream', b'data: {"choices":[]}\n\n'),
                ('sse', 'text/plain', b'event: message\ndata: {}'),
                ('empty', 'text/plain', b' '),
                ('encoding', 'application/json', b'\xff'),
                ('gzip', 'text/plain', b'\x1f\x8babc'),
                ('bom', 'application/json', b'\xef\xbb\xbf{}'),
                ('syntax', 'application/json', b'{"choices":['),
                ('truncated', 'application/truncated', b'{"choices":['),
                ('multiple', 'application/x-ndjson', b'{}\n{}'),
                ('text', 'text/plain', PRIVATE.encode()),
                ('large', 'text/plain', b'{' * 70000),
                ('shape', 'application/json', {'output_text': PRIVATE, PRIVATE: SECRET}),
                ('api_error', 'application/json', {'error': {'message': PRIVATE}}),
                ('incomplete', 'application/json', {'choices': [{'finish_reason':'length'}]}),
                ('content', 'application/json', {'choices': [{'message': {'content': PRIVATE}}]}),
                ('unexpected', 'application/json', {'choices': [{'message': {'content': '{}'}}]}),
                ('ok', 'text/plain', VALID)]:
            with self.subTest(code=code):
                self.replies.append((200, media, data))
                result = self.app.test_connection(self.params)
                self.check(result, code)
                if code == 'syntax':
                    self.assertIn('字符偏移', result['report'])
                if code in ('content', 'unexpected'):
                    self.assertEqual(result['status'], 'warning')

    def test_http_failure_and_temperature_fallback(self):
        for status in (302, 400, 401, 403, 404, 429, 502):
            self.replies.append((status, 'text/html', ('<html>' + PRIVATE + SECRET).encode()))
            self.check(self.app.test_connection(self.params), 'redirect' if status == 302 else f'http_{status}')
        self.replies.extend([(400, 'text/plain', ('不支持' * 70 + 'temperature ' + SECRET).encode()),
                             (200, 'application/json', VALID)])
        result = self.app.test_connection(self.params)
        self.check(result, 'ok')
        self.assertIn('兼容重试', result['report'])
        self.assertIn('temperature', self.calls[-2][2])
        self.assertNotIn('temperature', self.calls[-1][2])
        self.assertEqual(len(self.calls), 9)

    def test_responses_refusal_does_not_look_like_a_protocol_mismatch(self):
        data = {'output': [{'type': 'message', 'content': [{'type': 'refusal', 'refusal': PRIVATE}]}]}
        self.replies.append((200, 'application/json', data))
        self.check(self.app.test_connection(dict(self.params, wire_api='responses')), 'incomplete')

    def test_empty_sse_stream_and_stalled_http_error(self):
        self.replies.append((200, 'text/event-stream', b''))
        self.check(self.app.test_connection(self.params), 'sse')
        with patch('mip_to_cp.connection.build_opener') as opener:
            response = opener.return_value.open.return_value
            response.code = 401
            response.read1.side_effect = TimeoutError(PRIVATE)
            self.check(self.app.test_connection(self.params), 'http_401')

    def test_no_call_when_invalid_or_busy(self):
        for change, code in [
                ({'base_url': self.endpoint + '/chat/completions/'}, 'endpoint'),
                ({'base_url': self.endpoint + '/responses'}, 'endpoint'),
                ({'base_url': self.endpoint + '?key=' + SECRET}, 'settings'),
                ({'wire_api': PRIVATE}, 'settings'), ({'llm_model': ''}, 'missing_model'),
                ({'api_key': 'Bearer ' + SECRET}, 'key'), ({'llm_timeout': False}, 'timeout_setting'),
                ({'reasoning_summary': True}, 'settings')]:
            self.check(self.app.test_connection({**self.params, **change}), code)
        with self.app.probe_lock:
            self.check(self.app.test_connection(self.params), 'busy')
        self.assertEqual(self.calls, [])

    def test_only_use_saved_key_for_configured_service(self):
        params = dict(self.params, api_key='')
        with patch.dict(os.environ, {'LLM_API_KEY': SECRET, 'LLM_BASE_URL': self.endpoint}, clear=True):
            for base in [self.endpoint, self.endpoint + '/other']:
                self.replies.append((200, 'application/json', VALID))
                self.check(self.app.test_connection(dict(params, base_url=base)), 'ok')
        self.assertEqual(self.calls[0][1], 'Bearer ' + SECRET)
        self.assertIsNone(self.calls[1][1])
        self.assertEqual(self.calls[0][0], PATH + '/chat/completions')
        self.assertNotIn('stream', self.calls[0][2])

    def test_explicit_blank_overrides_defaults_and_never_sends_credentials(self):
        with patch.dict(os.environ, {'LLM_BASE_URL': self.endpoint, 'LLM_MODEL': MODEL,
                                     'LLM_API_KEY': SECRET}, clear=True):
            self.check(self.app.test_connection({'base_url': ''}), 'missing_url')
            self.check(self.app.test_connection({'llm_model': ' '}), 'missing_model')
            self.check(self.app.test_connection({'base_url': 'https://api.openai.com/v1'}), 'missing_key')
        self.assertEqual(self.calls, [])

    def test_transport_exceptions_do_not_disclose_details(self):
        for exc, code in [(socket.gaierror(PRIVATE), 'dns'), (TimeoutError(PRIVATE), 'timeout'),
                          (ConnectionRefusedError(PRIVATE), 'refused'),
                          (ssl.SSLCertVerificationError(PRIVATE), 'certificate')]:
            with patch('mip_to_cp.connection.build_opener') as opener:
                opener.return_value.open.side_effect = URLError(exc)
                self.check(self.app.test_connection(self.params), code)
                self.assertEqual(opener.return_value.open.call_args.kwargs['timeout'], 60)
