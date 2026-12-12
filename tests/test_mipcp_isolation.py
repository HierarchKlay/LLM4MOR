"""Check the boundary between new model requests and local post-run artifacts."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from llm_client import LLMHTTPError
from mip_to_cp.__main__ import execute, interface
from mip_to_cp.attachments import archive_evidence, extracted_evidence
from mip_to_cp.catalog import load_evidence
from mip_to_cp.generate import generate
from mip_to_cp.lessons import archive_lessons
from mip_to_cp.web import Dashboard

EXAMPLE = Path(__file__).resolve().parents[1] / 'example' / 'mip_to_cp'
MARKER = 'DO_NOT_REUSE_THIS_EXPERIMENT'


class IsolationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.old = self.root / 'runs' / 'previous'
        self.old.mkdir(parents=True)
        self.report = dict(instance='choice', status='COMPLETED', groups={
            'C': dict(status='OPTIMAL', verification='PASS', justification=MARKER)})
        archive_lessons(self.report, self.old)
        self.md = self.old / 'lessons' / 'README.md'
        self.assertIn(MARKER, self.md.read_text())

    def test_block_renamed_and_linked_notes_in_loose_or_zipped_evidence(self):
        docs = self.root / 'models'
        docs.mkdir()
        ordinary = docs / 'about.txt'
        ordinary.write_text('Exactly one contractor is needed.')
        renamed = docs / 'details.txt'
        shutil.copyfile(self.md, renamed)
        renamed_json = docs / 'description.md'
        shutil.copyfile(self.md.with_name('lessons.json'), renamed_json)
        alias = docs / 'notes.txt'
        internal = self.md.with_name('future.txt')
        internal.write_text(MARKER)
        alias.symlink_to(internal)
        self.assertEqual(load_evidence([ordinary, renamed, renamed_json, alias, internal, self.md],
                                       allow_reference_mzn=True), {str(ordinary): ordinary.read_text()})
        row = {'source_location': 'details.txt | description.md | about.txt'}
        bundle = self.root / 'models.zip'
        with ZipFile(bundle, 'w') as stream:
            for source in (renamed, renamed_json, ordinary):
                stream.write(source, source.name)
        for evidence in (archive_evidence(bundle, row), extracted_evidence(docs, row)):
            self.assertEqual(list(evidence.values()), [ordinary.read_text()])

    def test_prompt_is_identical_even_with_an_existing_archive(self):
        requests = []

        class Stub:
            def chat(self, messages, temperature):
                requests.append(json.dumps(messages, ensure_ascii=False))
                return (EXAMPLE / 'optimality_only.json').read_text()

        for name, extra in [('clean', {}), ('after', {'renamed.txt': self.md.read_text(),
                                                     'other/lessons/note.txt': MARKER})]:
            path = self.root / name
            path.mkdir()
            candidate = json.loads((EXAMPLE / 'optimality_only.json').read_text())
            (path / 'model.mzn').write_text(candidate['model'])
            (path / 'instance.dzn').write_text('')
            generate(path, client=Stub(), summary={}, evidence={'problem.txt': 'choose one', **extra})
        self.assertEqual(requests[0], requests[1])
        self.assertNotIn(MARKER, requests[1])

    def test_only_explicit_aggregate_lists_single_and_batch_lessons(self):
        app = Dashboard(self.root)
        batch = app.runs / 'another' / 'choice'
        batch.mkdir(parents=True)
        archive_lessons(self.report, batch)
        (app.runs / 'alias').symlink_to(self.old, target_is_directory=True)
        self.assertEqual({item['run_id'] for item in app.lessons()['items']}, {'previous', 'another'})
        self.assertNotIn(MARKER, json.dumps(app.history()))

    def test_no_repair_on_auth_error_and_no_key_or_diagnostics_in_lessons(self):
        out = self.root / 'failure'
        opts = interface().parse_args(['run', str(EXAMPLE / 'choice.mps'), '--output', str(out),
            '--llm-model', 'stub', '--base-url', 'http://localhost:8000/v1', '--no-native', '--live',
            '--repairs', '3'])
        with patch('mip_to_cp.experiment.solve', return_value=dict(status='UNKNOWN', seconds=1)), \
             patch('llm_client.LLMClient.chat', side_effect=LLMHTTPError(401, MARKER)) as chat:
            self.assertEqual(execute(opts), 1)
        self.assertEqual(chat.call_count, 1)
        report = json.loads((out / 'report.json').read_text())
        self.assertFalse(report['groups']['C']['repair_requested'])
        self.assertEqual(report['protocol']['lessons'], 'post_run_only')
        self.assertEqual(len(report['protocol']['system_prompt_sha256']), 64)
        card = (out / 'lessons' / 'lessons.json').read_text()
        self.assertNotIn(MARKER, card)
        self.assertIn('request', json.loads(card)['tags'])

    def test_demo_is_independent_of_index_and_openai_key_stays_with_official_service(self):
        app = Dashboard(self.root)
        shutil.copytree(EXAMPLE, self.root / 'example' / 'mip_to_cp')
        self.assertEqual(app.catalog({'scope':'demo'})['rows'][0]['instance'], 'choice')
        options = {'mode':'live', 'names':['choice'], 'scope':'demo', 'index':'/missing.csv',
                   'models':'/missing', 'solu':'/missing', 'llm_model':'gpt-5.4-mini',
                   'base_url':'https://api.openai.com/v1', 'wire_api':'responses'}
        with patch.dict('os.environ', {'OPENAI_API_KEY':'openai-test', 'LLM_API_KEY':'internal-test',
                                       'LLM_BASE_URL':'http://localhost:8000/v1'}):
            self.assertNotIn('openai-test', str(app.config()))
            cmd, env, total = app._command(options, app.runs / 'try')
            self.assertEqual(total, 1)
            self.assertNotIn('openai-test', ' '.join(cmd))
            self.assertEqual(env['OPENAI_API_KEY'], 'openai-test')
            self.assertNotIn('LLM_API_KEY', env)
            args = interface().parse_args(cmd[cmd.index('mip_to_cp')+1:])
            self.assertEqual(args.wire_api, 'responses')
            self.assertIsNone(args.index)
            self.assertIsNone(args.solu)
            self.assertIsNone(args.candidate)
            self.assertEqual([p.name for p in args.evidence], ['problem.txt'])
            options['base_url'] = 'http://localhost:8000/v1'
            _, env, _ = app._command(options, app.runs / 'other')
            self.assertNotIn('OPENAI_API_KEY', env)
            self.assertEqual(env['LLM_API_KEY'], 'internal-test')
            options['names'] = ['my-instance']
            with self.assertRaises(ValueError):
                app._command(options, app.runs / 'not-demo')
