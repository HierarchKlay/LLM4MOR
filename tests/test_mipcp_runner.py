import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from mip_to_cp.runner import _read_events, solve


class MiniZincRunnerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        (self.directory / 'instance.dzn').touch()

    def run_model(self, text, **parameters):
        binary = os.environ.get('MIPCP_MINIZINC') or shutil.which('minizinc')
        if not binary:
            self.skipTest('MiniZinc with OR-Tools CP-SAT is required')
        (self.directory / 'model.mzn').write_text(text, encoding='utf-8')
        result = solve(self.directory, minizinc=binary, solver='or-tools', seconds=10, workers=1, **parameters)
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
        self.assertTrue(result['progress_complete'])
        self.assertTrue(any(e.get('final_incumbent') for e in result['progress']))
        self.assertLessEqual(result['first_solution_seconds'], result['proof_seconds'])
        self.assertLessEqual(result['proof_seconds'], result['seconds'])
        self.assertIn('AUTOMATIC_SEARCH', result['backend_parameters'])
        self.assertIn('absolute_gap_limit: 0', result['backend_parameters'])
        self.assertIn('relative_gap_limit: 0', result['backend_parameters'])
        self.assertIn('random_seed: 0', result['backend_parameters'])
        self.assertIn('-f', result['command'])

    def test_default_search_with_explicit_seed(self):
        result = self.run_model('array[1..2] of var 0..3: x; constraint sum(x)=3; '
                                'solve maximize x[1];', cp_search='default', seed=17)
        self.assertEqual(result['status'], 'OPTIMAL', result)
        self.assertNotIn('-f', result['command'])
        self.assertIn('FIXED_SEARCH', result['backend_parameters'])
        self.assertIn('random_seed: 17', result['backend_parameters'])
        self.assertEqual(result['applied_options']['num_workers'], 1)

    def read_transcript(self, records, observed_after=None):
        path = self.directory / 'input.jsonl'
        path.write_text(''.join(json.dumps(record) + '\n' for record in records))
        result = dict(progress=[], bound=None, method=None, values=None, objective=None,
                      first_solution_seconds=None)
        observations = []
        if observed_after:
            lengths = [len(line) for line in path.read_bytes().splitlines(keepends=True)]
            observations = [(sum(lengths[:count]), seconds) for count, seconds in observed_after]
        _read_events(path, result, timed_out=False, file_observations=observations)
        return result

    def test_unknown_domain_update_has_bound_and_no_incumbent(self):
        for method, expected in (('minimize', -4), ('maximize', 101)):
            with self.subTest(method=method):
                result = self.read_transcript([
                    {'type': 'statistics', 'statistics': {'method': method}},
                    {'type': 'comment', 'comment': '%% #Bound  1.22s best:inf  next:[-4,101] initial_domain'},
                    {'type': 'comment', 'comment': '%% objective: 11145'},
                    {'type': 'status', 'status': 'UNKNOWN', 'time': 1600},
                    {'type': 'statistics', 'statistics': {'nSolutions': 0}},
                ])
                self.assertIsNone(result['objective'])
                self.assertIsNone(result['first_solution_seconds'])
                self.assertEqual(result['bound'], expected)
                self.assertEqual(result['progress'], [{'seconds': 1.6, 'bound': expected}])

    def test_timed_bound_before_first_or_any_incumbent(self):
        records = [
            {'type': 'statistics', 'statistics': {'method': 'minimize'}},
            {'type': 'comment', 'comment': '%% #Bound 0.00s best:inf next:[0,99]'},
            {'type': 'comment', 'comment': '%% #Bound 0.02s best:inf next:[4,99]'},
            {'type': 'status', 'status': 'UNKNOWN', 'time': 900},
        ]
        result = self.read_transcript(records, observed_after=[(2, 0.5), (3, 0.8), (4, 0.95)])
        self.assertEqual(result['progress'][:2],
                         [{'seconds': 0.5, 'bound': 0}, {'seconds': 0.8, 'bound': 4}])
        self.assertIsNone(result['first_solution_seconds'])
        records.insert(3, {'type': 'solution', 'output': {'json': {'x': [5], '_objective': 5}},
                           'time': 750})
        result = self.read_transcript(records, observed_after=[(2, 0.5), (4, 0.8), (5, 0.95)])
        self.assertEqual(result['first_solution_seconds'], 0.75)
        self.assertEqual([e['seconds'] for e in result['progress']], [0.5, 0.75, 0.8, 0.9])

    def test_missing_last_timestamp_does_not_verify_earlier_assignment(self):
        first = {'type': 'solution', 'output': {'json': {'x': [1, 0], '_objective': 3}}, 'time': 400}
        last = {'type': 'solution', 'output': {'json': {'x': [0, 1], '_objective': 3}}}
        result = self.read_transcript([first, last, {'type': 'status', 'status': 'SATISFIED', 'time': 900}])
        self.assertEqual(result['first_solution_seconds'], 0.4)
        self.assertFalse(result['progress_complete'])
        self.assertNotIn('final_incumbent', result['progress'][0])
        self.assertEqual(result['values'], [0, 1])

    def test_invalid_seed_and_search(self):
        for params in ({'seed': -1}, {'seed': True}, {'seed': 2147483648}, {'cp_search': 'anything'}):
            result = solve(self.directory, minizinc='missing-binary', solver='cp-sat', seconds=1,
                           workers=1, **params)
            self.assertEqual(result['status'], 'ERROR')
            self.assertIn('seed or search', result['diagnostic'])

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
if '--version' in sys.argv:
    print('MiniZinc fixture')
elif '--solvers-json' in sys.argv:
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
