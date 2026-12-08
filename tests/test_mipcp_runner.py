import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from mip_to_cp.runner import solve


class MiniZincRunnerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        (self.directory / 'instance.dzn').touch()

    def run_model(self, text):
        binary = os.environ.get('MIPCP_MINIZINC') or shutil.which('minizinc')
        if not binary:
            self.skipTest('MiniZinc with OR-Tools CP-SAT is required')
        (self.directory / 'model.mzn').write_text(text, encoding='utf-8')
        result = solve(self.directory, minizinc=binary, solver='or-tools', seconds=10, workers=1)
        if result['diagnostic'] == 'No installed OR-Tools CP-SAT MiniZinc configuration found':
            self.skipTest(result['diagnostic'])
        return result

    def test_actual_optimization_and_transcript(self):
        result = self.run_model('array[1..2] of var 0..3: x; constraint x[1]+x[2]=3; '
                                'solve maximize 2*x[1]+x[2];')
        self.assertEqual((result['status'], result['objective'], result['values'], result['bound']),
                         ('OPTIMAL', 6, [3, 0], 6), result)
        self.assertTrue((self.directory / 'model.fzn').is_file())
        events = [json.loads(line)['type'] for line in
                  (self.directory / 'solver.jsonl').read_text().splitlines()]
        self.assertIn('statistics', events)
        self.assertIn('solution', events)

    def test_actual_infeasible_and_missing_output(self):
        result = self.run_model('array[1..1] of var 0..1: x; constraint x[1]=2; solve minimize x[1];')
        self.assertEqual(result['status'], 'INFEASIBLE', result)
        self.assertIsNone(result['values'])
        result = self.run_model('var 0..1: different_name; solve minimize different_name;')
        self.assertEqual(result['status'], 'ERROR', result)
        self.assertIn('array named x', result['diagnostic'])

    def test_unrelated_solver_rejected_before_execution(self):
        result = solve(self.directory, minizinc='missing-executable', solver='gecode', seconds=1, workers=1)
        self.assertEqual(result['status'], 'ERROR')
        self.assertIn('CP-SAT', result['diagnostic'])

    @unittest.skipUnless(os.name == 'posix', 'requires executable test fixture')
    def test_hard_timeout_preserves_complete_incumbent(self):
        # Exercise the driver boundary: interrupt a process halfway through its next JSON record.
        script = self.directory / 'minizinc'
        script.write_text("""#!/usr/bin/env python3
import sys, time
if '--solvers-json' in sys.argv:
    print('[{"id":"cp-sat","name":"OR Tools CP-SAT"}]')
else:
    print('{"type":"statistics","statistics":{"objectiveBound":0}}')
    print('{"type":"solution","output":{"json":{"x":[2],"_objective":2}}}')
    print('{"type":"sol', end='', flush=True)
    time.sleep(60)
""", encoding='utf-8')
        script.chmod(0o755)
        result = solve(self.directory, minizinc=str(script), solver='cp-sat', seconds=0.05, workers=1)
        self.assertEqual(result['status'], 'FEASIBLE', result)
        self.assertEqual((result['values'], result['objective'], result['bound']), ([2], 2, 0))
        self.assertIn('time limit', result['diagnostic'])


if __name__ == '__main__':
    unittest.main()
