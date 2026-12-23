"""D integration tests with a local synthetic MPS and scripted candidate text."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import highspy

import engine


# The fixture already has a+b <= 1, y >= a and y >= b, with all three binary.
# The valid cut a+b <= y strengthens its LP relaxation from -3.5 to -2.
LINEAR = r"""
predicate binary_col(int: j) = lb[j] = 0 /\ ub[j] = 1;
function int: span(int: j) = ub[j] - lb[j];
function var int: units(var int: a, var int: b) = a + b;
predicate enough(var int: a, var int: b, var int: y, int: k) = units(a,b) <= k*y;
constraint if forall(j in 1..3)(binary_col(j))
           then enough(x[1],x[2],x[3],span(1)) else true endif;
"""
PRODUCT = """
function var int: joint(var int: a, var int: b) = a*b;
predicate compatible(var int: a, var int: b) = joint(a,b) = 0;
constraint compatible(x[1],x[2]);
"""


class ScriptedClient:
    def __init__(self, snippets):
        self.snippets = iter(snippets)
        self.tasks = []

    def chat(self, messages, temperature):
        task = json.loads(messages[1]['content'])
        self.tasks.append(task)
        model = task['canonical_model'].replace('var int: objective', next(self.snippets) + 'var int: objective')
        return json.dumps(dict(model=model, mapping='identity', kind='feasible_set', justification='fixture'))


class DHelpersTest(unittest.TestCase):
    def submit(self, *snippets):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.work = root/'submission'
        source = engine.HERE/'demo.mps'
        engine.read_mps(source).write_linear(root/'original')
        case = dict(instance='demo', dzn_sha256=engine.file_hash(root/'original/instance.dzn'))
        self.client = ScriptedClient(snippets)
        with contextlib.redirect_stdout(io.StringIO()):
            result = engine.run_case(source, case, self.work, 'D', self.client, {}, budget=20)
        self.assertEqual(len(self.client.tasks), len(snippets))
        self.assertEqual(len(result['attempts']), len(snippets))
        return result

    def check_product_rejected(self, trial):
        self.assertEqual(trial['status'], 'ERROR')
        self.assertFalse(trial['valid'])
        self.assertFalse(trial['highs_started'])
        self.assertEqual(trial['failure_stage'], 'flat_zinc')
        self.assertIn('int_times', trial['failure_reason'])
        folder = self.work/f"trial-{trial['attempt']}"
        self.assertTrue((folder/'compile.log').exists())
        for name in ('model.mps', 'model.mps.tmp', 'worker.log'):
            self.assertFalse((folder/name).exists())

    def test_linear_helpers_survive_export(self):
        result = self.submit(LINEAR)
        self.assertTrue(result['valid'])
        trial = result['attempts'][0]
        self.assertTrue(trial['model_changed'])
        self.assertTrue(trial['highs_started'])
        self.assertEqual(trial['status'], 'OPTIMAL')
        self.assertEqual(trial['original_objective'], '-2')
        self.assertEqual(trial['verification'], 'PASS')
        self.assertTrue(trial['official_checker']['accepted'])
        # The integer optimum alone cannot detect a silently dropped cut.
        lp = highspy.Highs()
        lp.setOptionValue('output_flag', False)
        lp.setOptionValue('threads', 1)
        lp.setOptionValue('solve_relaxation', True)
        lp.readModel(str(self.work/'trial-1/model.mps'))
        lp.run()
        self.assertEqual(lp.getModelStatus(), highspy.HighsModelStatus.kOptimal)
        self.assertAlmostEqual(lp.getObjectiveValue(), -2.)

    def test_product_rejected_after_flattening_and_repaired(self):
        result = self.submit(PRODUCT, LINEAR)
        self.check_product_rejected(result['attempts'][0])
        repair = self.client.tasks[1]['repair']
        self.assertIn(PRODUCT, repair['current_candidate'])
        self.assertIn('int_times', repair['diagnostic'])
        self.assertNotIn(str(self.work), repair['diagnostic'])
        self.assertTrue(result['valid'])
        self.assertTrue(result['attempts'][1]['highs_started'])
        self.assertEqual(result['attempts'][1]['verification'], 'PASS')

    def test_repeated_product_stops_after_one_repair(self):
        result = self.submit(PRODUCT, PRODUCT)
        self.assertFalse(result['valid'])
        for trial in result['attempts']:
            self.check_product_rejected(trial)
