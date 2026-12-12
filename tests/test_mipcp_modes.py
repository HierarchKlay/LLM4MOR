"""Exercise the CLI and exact checker without an API or optional solver packages."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from mip_to_cp.__main__ import execute, interface
from mip_to_cp.mps import _scaled_data


EXAMPLE = Path(__file__).resolve().parents[1] / 'example' / 'mip_to_cp'
DIRECT = ('--linear-backend', 'ortools')


def solved(objective, values):
    return dict(status='OPTIMAL', seconds=1, objective=objective, bound=objective, values=values)


class LinearBackendTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / 'out'

    def args(self, *options):
        args = interface().parse_args(['run', str(EXAMPLE / 'choice.mps'), '--output', str(self.output),
                                       '--no-native', '--seconds', '10', *options])
        args.checker = None
        return args

    def run_case(self, *options):
        self.assertEqual(execute(self.args(*options)), 0)
        return json.loads((self.output / 'report.json').read_text())

    def test_native_baseline_never_scales_or_flattens(self):
        with patch('mip_to_cp.mps._scaled_data', side_effect=AssertionError('unexpected scaling')), \
             patch('mip_to_cp.experiment.solve', side_effect=AssertionError('unexpected MiniZinc')), \
             patch('mip_to_cp.native_sat.solve_native_sat',
                   return_value=solved(2.5, dict(A=0, B=1, C=0))) as sat:
            report = self.run_case(*DIRECT)
        self.assertEqual(sat.call_args.args[0], EXAMPLE / 'choice.mps')
        self.assertEqual(report['matrix']['representation'], 'original_mps')
        self.assertFalse((self.output / 'B-linear').exists())
        self.assertEqual(report['groups']['B']['original_bound'], '5/2')
        self.assertEqual(report['groups']['B']['verification'], 'PASS')

    def test_default_still_uses_integer_minizinc(self):
        with patch('mip_to_cp.native_sat.solve_native_sat', side_effect=AssertionError('unexpected SAT import')), \
             patch('mip_to_cp.experiment.solve', return_value=solved(10, [1, 0, 0])) as linear:
            report = self.run_case()
        self.assertEqual(linear.call_args.args[0], self.output / 'B-linear')
        self.assertEqual(report['protocol']['linear_backend'], 'minizinc')
        self.assertEqual(report['matrix']['objective_scale'], 4)
        self.assertEqual(report['groups']['B']['original_objective'], '5/2')

    def test_native_b_claim_cannot_trigger_a_c_repair(self):
        # A deliberately wrong B proof has a feasible assignment. Its bound
        # contradicts C's better assignment and would force a repair if reused.
        with patch('mip_to_cp.mps._scaled_data', wraps=_scaled_data) as scale, \
             patch('mip_to_cp.native_sat.solve_native_sat', return_value=solved(3.75, dict(A=0, B=0, C=1))), \
             patch('mip_to_cp.experiment.solve', return_value=solved(10, [1, 0, 0])) as cp, \
             patch('llm_client.LLMClient.chat', return_value=(EXAMPLE / 'optimality_only.json').read_text()) as chat:
            report = self.run_case(*DIRECT, '--live', '--base-url', 'http://localhost:8000/v1',
                                   '--llm-model', 'stub', '--repairs', '1')
        scale.assert_called_once()
        chat.assert_called_once()
        cp.assert_called_once()
        self.assertEqual(report['groups']['B']['original_bound'], '15/4')
        self.assertEqual(report['groups']['C']['original_objective'], '5/2')
        self.assertNotIn('contradiction', report['groups']['C'])
        data = self.output / 'C-structured/run-001/instance.dzn'
        self.assertIn('cost = [10, 10, 15];', data.read_text())

    def test_incompatible_modes_rejected_before_reading_input(self):
        for flags in [(*DIRECT, '--live', '--skip-linear'), (*DIRECT, '--live', '--matrix-context', 'fzn'),
                      (*DIRECT, '--live', '--matrix-context', 'both'), ('--reasoning-effort', 'low'),
                      ('--live', '--reasoning-summary'),
                      ('--live', '--wire-api', 'responses', '--reasoning-summary', '--reasoning-effort', 'none')]:
            args = self.args(*flags)
            args.no_native = False
            with self.subTest(flags=flags), self.assertRaisesRegex(ValueError, 'requires B|FlatZinc|[Rr]easoning'):
                execute(args)
            self.assertFalse(self.output.exists())
