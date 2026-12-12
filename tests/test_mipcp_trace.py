import json
from pathlib import Path
import tempfile
import unittest

from mip_to_cp.trace import read_trace


class TraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'example'
        self.log = self.root / 'C-structured' / 'llm'
        self.first = self.log / 'attempt-001'
        self.first.mkdir(parents=True)
        self.write(self.root / 'report.json', dict(instance='choice', llm_model='original-model', attempts=[
            dict(verification='FAIL', failure_reason='original row ASSIGN', repair_requested=True),
            dict(verification='PASS')]))
        self.initial = [
            dict(role='system', content='Translate MIP to CP'),
            dict(role='user', content=json.dumps(dict(canonical_model='solve minimize objective;',
                                                     instance_data={'bytes': 2, 'text': 'ok'})))]
        self.write(self.first / 'prompt.json', self.initial)

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data), encoding='utf-8')

    def get(self, **params):
        return read_trace(self.root, 'choice', params)

    def test_query_and_repair_are_separate_and_match_the_correct_reply(self):
        query = {'query': {'kind': 'rows', 'count': 1}}
        self.write(self.first / 'query-1.txt', query)
        history = self.initial + [dict(role='assistant', content=json.dumps(query)),
                                  dict(role='user', content=json.dumps({'result': '{"rows":[1]}'}))]
        self.write(self.first / 'prompt-2.json', history)
        self.write(self.first / 'reply.txt', {'model': 'first model', 'mapping': 'identity'})
        self.write(self.first / 'classification.json', {'kind': 'optimality_only', 'mapping': 'identity'})
        (self.first / 'candidate.mzn').write_text('first model')
        self.write(self.first / 'calls.json', {'calls': [
            {'call': 1, 'seconds': .5, 'usage': {'input_tokens': 12, 'cached_tokens': 0}},
            {'call': 2, 'seconds': 3, 'model': 'resolved-model', 'reasoning_summary': 'public summary',
             'summary_requested': True, 'usage': {'output_tokens': 48, 'reasoning_tokens': 28}}]})
        second = self.log / 'attempt-002'
        second.mkdir()
        repair = {'repair': {'diagnostic': 'original row ASSIGN',
                             'previous_claim_and_mapping': '{"kind":"optimality_only"}'}}
        self.write(second / 'prompt.json', [self.initial[0], {'role': 'user', 'content': json.dumps(repair)}])
        self.write(second / 'reply.txt', {'model': 'fixed model'})
        first = self.get()
        self.assertEqual(first['requests'], [1, 2])
        self.assertEqual(first['attempts'], [1, 2])
        self.assertEqual(first['reply'], query)
        self.assertEqual(first['call']['usage']['cached_tokens'], 0)
        self.assertIsNone(first['call']['usage']['total_tokens'])
        self.assertEqual(first['messages'][1]['content']['instance_data']['text'], 'ok')
        self.assertNotIn('first model', json.dumps(first))
        self.assertNotIn('public summary', json.dumps(first))
        answer = self.get(attempt='1', request='2')
        self.assertEqual(answer['messages'][-1]['content']['result'], {'rows': [1]})
        self.assertEqual(answer['candidate'], 'first model')
        self.assertEqual(answer['claim']['kind'], 'optimality_only')
        self.assertTrue(answer['repair_requested'])
        self.assertEqual(answer['diagnostic'], 'original row ASSIGN')
        self.assertEqual(answer['call']['usage']['reasoning_tokens'], 28)
        self.assertEqual(answer['call']['reasoning_summary'], 'public summary')
        self.assertNotIn('fixed model', json.dumps(answer))
        fixed = self.get(attempt='2')
        self.assertEqual(fixed['messages'][1]['content']['repair']['previous_claim_and_mapping']['kind'],
                         'optimality_only')
        self.assertEqual(fixed['verification'], 'PASS')
        self.assertEqual(fixed['reply']['model'], 'fixed model')

    def test_legacy_without_calls_and_empty_history(self):
        (self.first / 'reply.txt').write_text('```json\n{"model":"legacy"}\n```')
        trace = self.get()
        self.assertEqual(trace['reply'], {'model': 'legacy'})
        self.assertIsNone(trace['call'])
        self.assertEqual(trace['model'], 'original-model')
        self.first.rename(self.log / 'irrelevant')
        self.assertFalse(self.get()['attempts'])

    def test_secrets_and_nonpublic_response_fields_do_not_reach_the_browser(self):
        secret = 'canaryvalue'
        self.write(self.first / 'calls.json', {'calls': [
            {'call': 1, 'reasoning': secret, 'encrypted_content': secret, 'headers': {'key': secret},
             'usage': {'private': secret, 'input_tokens': 9}, 'error': 'Authorization: Bearer ' + secret,
             'prompt_file': '/invalid', 'reasoning_summary': 'public summary'}]})
        self.write(self.first / 'prompt.json', [*self.initial,
            dict(role='user', content=json.dumps({'api_key': secret, 'data': 'api_key=' + secret})),
            dict(role='assistant', content='<think>' + secret + '</think>Public answer')])
        self.write(self.first / 'reply.txt', {'model': 'OK', 'reasoning_content': secret,
                                             'mapping': 'sk-proj-' + secret})
        trace = json.dumps(self.get())
        self.assertNotIn(secret, trace)
        self.assertNotIn('/invalid', trace)
        self.assertIn('public summary', trace)
        self.assertIn('Public answer', trace)

    def test_case_and_path_limits(self):
        with self.assertRaises(ValueError):
            read_trace(self.root, 'other', {})
        for params in ({'request': '0'}, {'attempt': '../x'}, {'request': '2'}, {'attempt': '2'},
                       {'attempt': '9'*5000}, {'filename': 'report.json'}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.get(**params)
        for name in ('prompt.json', 'attempt-001', 'llm', 'C-structured', 'example'):
            path = next(p for p in (self.first / 'prompt.json', self.first, self.log, self.log.parent,
                                    self.root) if p.name == name)
            dest = path.with_name('outside')
            path.rename(dest)
            try:
                path.symlink_to(dest, target_is_directory=dest.is_dir())
            except OSError:
                self.skipTest('Symlink creation unavailable')
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.get()
            path.unlink()
            dest.rename(path)

    def test_invalid_reply_or_oversized_archive_does_not_block_the_other_fields(self):
        (self.first / 'prompt.json').write_text('x' * (1024*1024 + 1))
        (self.first / 'calls.json').write_text('{[]')
        (self.first / 'reply.txt').write_text('invalid model')
        result = self.get()
        self.assertEqual(result['reply'], 'invalid model')
        self.assertFalse(result['messages'])
        self.assertIsNone(result['call'])
        self.assertGreaterEqual(len(result['notices']), 2)


if __name__ == '__main__':
    unittest.main()
