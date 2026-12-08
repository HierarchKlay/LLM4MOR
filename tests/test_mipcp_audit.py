from fractions import Fraction
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from mip_to_cp.audit import audit
from mip_to_cp.mps import Model, Row


class AuditTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        (self.directory / 'instance.dzn').write_text('')
        self.candidate = self.directory / 'model.mzn'
        self.candidate.write_text('array[1..1] of var 0..2: x; solve minimize x[1]+1;')
        self.model = Model(['x'], 'min', [(0, 2)], [], [Fraction(1, 2)], Fraction(1, 2), 2, {})

    def check(self, kind='feasible_set', limit=3, seconds=10, real=False):
        binary = 'minizinc'
        if real:
            binary = os.environ.get('MIPCP_MINIZINC') or shutil.which('minizinc')
            if not binary:
                self.skipTest('MiniZinc with CP-SAT is required')
        result = audit(self.model, self.directory, kind=kind, limit=limit,
                       minizinc=binary, solver='cp-sat', seconds=seconds, workers=1)
        if real and 'No installed OR-Tools CP-SAT' in result['diagnostic']:
            self.skipTest(result['diagnostic'])
        return result

    def test_real_projected_feasibility_and_pruning(self):
        self.assertEqual(self.check(real=True)['status'], 'PASS')
        self.candidate.write_text(self.candidate.read_text() + '\nconstraint x[1] != 2;')
        result = self.check(real=True)
        self.assertEqual((result['status'], result['counterexample']), ('FAIL', [2]), result)
        result = self.check('optimality_only', real=True)
        self.assertEqual((result['status'], result['pruned'], result['candidate_best_scaled']),
                         ('PASS', 1, 1), result)
        self.candidate.write_text(self.candidate.read_text() + '\nconstraint x[1] != 0;')
        self.assertEqual(self.check('optimality_only', real=True)['status'], 'FAIL')

    def test_real_spurious_assignment_and_objective(self):
        self.model.rows.append(Row('minimum', Fraction(1), None, ((0, Fraction(1)),)))
        result = self.check(real=True)
        self.assertEqual((result['status'], result['counterexample']), ('FAIL', [0]), result)
        self.model.rows.clear()
        self.candidate.write_text('array[1..1] of var 0..2: x; solve minimize x[1];')
        self.assertEqual(self.check(real=True)['status'], 'FAIL')
        self.candidate.write_text('array[1..1] of var 0..2: x; solve maximize x[1]+1;')
        self.assertEqual(self.check(real=True)['status'], 'FAIL')

    def test_extra_domain_and_nonoptimal_auxiliary_extension(self):
        self.candidate.write_text('array[1..1] of var -1..2: x; solve minimize x[1]+1;')
        result = self.check(real=True)
        self.assertEqual((result['status'], result['counterexample']), ('FAIL', [-1]), result)
        # At each pinned x the best y is zero and gives exactly the original objective.
        # A candidate solution with y=1 previously escaped all optimum-at-pin comparisons.
        self.candidate.write_text('array[1..1] of var 0..2: x; var 0..1: y; '
                                  'var int: objective = x[1]+1+y; solve minimize objective;')
        result = self.check('optimality_only', real=True)
        self.assertEqual((result['status'], result['checked']), ('FAIL', 0), result)
        self.assertIn('auxiliary extension', result['diagnostic'])

    def test_unknown_and_original_box_limits(self):
        with patch('mip_to_cp.audit.solve') as run:
            self.assertEqual(self.check(limit=0)['status'], 'SKIPPED')
            self.assertEqual(self.check(limit=2)['status'], 'SKIPPED')
            self.assertEqual(self.check(seconds=0)['status'], 'INCONCLUSIVE')
            run.assert_not_called()
            run.return_value = dict(status='UNKNOWN', values=None, objective=None, diagnostic='time limit')
            result = self.check()
            self.assertEqual((result['status'], result['checked']), ('INCONCLUSIVE', 0))
            self.assertEqual(result['violation_status'], 'UNKNOWN')


if __name__ == '__main__':
    unittest.main()
