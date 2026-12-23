"""Guard and feedback checks with synthetic responses only."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import engine
from mip_to_cp.generate import validate_candidate
from service import clean_export


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.source=engine.HERE/'demo.mps'
        engine.read_mps(self.source).write_linear(self.root/'original')
        self.base=(self.root/'original/model.mzn').read_text()
        self.case=dict(instance='synthetic',dzn_sha256=engine.file_hash(self.root/'original/instance.dzn'))

    def inject(self,text):
        return self.base.replace('var int: objective',text+'\nvar int: objective')

    def test_prohibited_words_and_positions(self):
        prefix='% annotation and predicate\n/* output\n   trace */\nbool: my_predicate = true;\n    '
        for word in ('predicate','function','assert','abort','annotation','seq_search','float_search',
                     'trace','output','read_int','read_ints','read_string','read_float','read_bool',
                     'read_line','read_data','read_file','write_file','file_path','warm_start','int_search'):
            with self.subTest(word=word):
                source=self.inject(prefix+word+' local_only;')
                with self.assertRaises(engine.GuardViolation) as caught:
                    engine.guard(self.base,source)
                error=caught.exception
                line=source[:source.index(word+' local_only')].count('\n')+1
                self.assertEqual(error.issue,dict(keyword=word,line=line,column=5))
                self.assertIn(word,error.feedback())
                self.assertIn(f'model.mzn:{line}.5',error.feedback())
                self.assertNotIn('local_only',str(error)+error.feedback())
        with self.assertRaises(ValueError):
            engine.guard(self.base,self.inject('include "globals.mzn";'))
        with self.assertRaisesRegex(ValueError,'No strings'):
            engine.guard(self.base,self.inject('string: sample="predicate";'))

    def test_permitted_inline_checks(self):
        annotated=self.inject('% predicate\n/* assert output */')
        self.assertFalse(engine.guard(self.base,annotated))
        source=self.inject('bool: predicate_ok = forall(i in 1..2)(i > 0);\n'
                           'constraint if predicate_ok then x[1] >= 0 else true endif;')
        self.assertTrue(engine.guard(self.base,source))

    def test_prompt_and_targeted_repair(self):
        self.assertNotIn('via parameter predicates',engine.PROMPT)
        self.assertIn('Never define a predicate or function',engine.PROMPT)
        self.assertEqual(engine.LEGACY_POLICY['prompt_sha256'],
                         '5a690c8a3c76b068940ed19909fc5688e46060f8abf5132555784a3aa1231839')
        for legacy,policy in [(False,engine.POLICY),(True,engine.LEGACY_POLICY)]:
            with self.subTest(legacy=legacy):
                self.assertEqual(engine.system_prompt('C',legacy),engine.CP_PROMPT)
                messages=[]
                def reply(_,msg,temperature):
                    messages.append(msg)
                    snippet=('predicate private_name(int: a) = a > 0;' if len(messages)==1
                             else 'output [show(x)];')
                    return json.dumps(validate_candidate(dict(kind='feasible_set',justification='fixture',
                              mapping='identity',model=self.inject(snippet))))
                client=type('Mock',(),dict(chat=reply))()
                with contextlib.redirect_stdout(io.StringIO()),patch('engine.solve_trial') as solve:
                    record=engine.run_case(self.source,self.case,self.root/str(legacy),'D',client,{},legacy=legacy)
                solve.assert_not_called()
                self.assertEqual(len(messages),2)
                self.assertEqual(len(record['attempts']),2)
                for msg in messages:
                    self.assertEqual(hashlib.sha256(msg[0]['content'].encode()).hexdigest(),policy['prompt_sha256'])
                self.assertEqual(record['protocol']['prompt_sha256'],policy['prompt_sha256'])
                self.assertEqual(clean_export(record)['protocol']['guard_feedback'],'keyword-v1')
                hint=json.loads(messages[1][1]['content'])['repair']['diagnostic']
                self.assertIn('predicate',hint)
                self.assertIn('model.mzn:',hint)
                self.assertNotIn('private_name',hint)
                self.assertFalse(record['valid'])
                for run,word in zip(record['attempts'],('predicate','output')):
                    self.assertEqual(run['guard_issue']['keyword'],word)
                    self.assertIn(word,run['failure_reason'])
                    self.assertFalse(run['highs_started'])
                    self.assertIsNone(run['solve_seconds'])
