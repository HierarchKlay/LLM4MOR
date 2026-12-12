import gzip
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from mip_to_cp.experiment import verify_run
from mip_to_cp.mps import read_mps
from mip_to_cp.native_sat import _collect, _empty, solve_native_sat


CHOICE = Path(__file__).resolve().parents[1] / 'example' / 'mip_to_cp' / 'choice.mps'
NATIVE = importlib.util.find_spec('ortools') is not None


class NativeSatTests(unittest.TestCase):
    def test_missing_python_package_never_falls_back_to_flatzinc(self):
        with patch.dict(sys.modules, {'ortools': None}):
            result = solve_native_sat(CHOICE, Path('.'), seconds=30, workers=1)
        self.assertEqual(result['status'], 'UNAVAILABLE')
        self.assertIn('ortools', result['diagnostic'])
        self.assertIsNone(result['values'])
        json.dumps(result, allow_nan=False)

    def test_invalid_parameters_do_not_launch_solver(self):
        with patch('mip_to_cp.native_sat.subprocess.run') as launch:
            for seconds, workers, seed in ((float('nan'), 1, 0), (1, 0, 0), (1, 1, -1), (1, True, 0)):
                run = solve_native_sat(CHOICE, Path('.'), seconds=seconds, workers=workers, seed=seed)
                self.assertEqual(run['status'], 'ERROR')
            launch.assert_not_called()

    def test_absent_solution_and_optional_proto_fields(self):
        solver = Mock()
        solver.status.return_value.name = 'NOT_SOLVED'
        result = _empty()
        _collect(result, Mock(), solver)
        solver.response.assert_not_called()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertIsNone(result['objective'])
        self.assertIsNone(result['bound'])
        solver.status.return_value.name = 'FEASIBLE'
        solver.has_solution.return_value = True
        response = solver.response.return_value
        response.variable_value = [0.0]
        response.HasField.side_effect = lambda field: field == 'objective_value'
        response.objective_value = 0.0
        model = Mock()
        model.num_variables.return_value = 1
        model.var_name.return_value = 'C'
        _collect(result, model, solver)
        self.assertEqual(result['objective'], 0.0)
        self.assertIsNone(result['bound'])
        self.assertIsNone(result['first_solution_seconds'])
        self.assertFalse(result['progress_complete'])
        response.HasField.side_effect = lambda field: False
        with self.assertRaises(ValueError):
            _collect(_empty(), model, solver)

    @unittest.skipUnless(NATIVE, 'Install optional ortools to run the native SAT solver')
    def test_choice_original_units_budget_and_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = solve_native_sat(CHOICE, root, seconds=15, workers=1, seed=19)
            self.assertEqual((run['status'], run['solver_status']), ('OPTIMAL', 'OPTIMAL'), run)
            self.assertEqual((run['objective'], run['bound']), (2.5, 2.5))
            self.assertEqual(set(run['values']), {'A', 'B', 'C'})
            self.assertEqual(run['model_sense'], 'min')
            self.assertEqual((run['model_columns'], run['model_rows']), (3, 1))
            options = run['applied_options']
            self.assertEqual((options['num_workers'], options['random_seed']), (1, 19))
            self.assertEqual((options['absolute_gap_limit'], options['relative_gap_limit']), (0, 0))
            self.assertLess(options['max_time_in_seconds'], 15)
            self.assertGreaterEqual(run['input_seconds'], run['read_model_seconds'])
            self.assertAlmostEqual(run['seconds'], run['input_seconds'] + run['solve_seconds'])
            self.assertTrue(run['progress'][0]['final_incumbent'])
            self.assertIn('random_seed: 19', (root / 'solver.log').read_text())
            self.assertTrue((root / 'solver.stderr').is_file())
            verify_run(run, read_mps(CHOICE), CHOICE, root, None, native=True)
            self.assertEqual((run['verification'], run['original_objective']), ('PASS', '5/2'))
            json.dumps(run, allow_nan=False)

    @unittest.skipUnless(NATIVE, 'Install optional ortools to run the native SAT solver')
    def test_gzip_maximize_original_offset_and_nonintegral_row(self):
        mps = CHOICE.read_text().replace('ROWS\n', 'OBJSENSE\n MAX\nROWS\n')
        mps = mps.replace('ASSIGN               1', 'ASSIGN             0.5')
        mps = mps.replace('RHS\n', 'RHS\n    RHS1      COST              -0.35\n')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'cost.mps.gz'
            source.write_bytes(gzip.compress(mps.encode()))
            run = solve_native_sat(source, root, seconds=15, workers=2)
            self.assertEqual(run['status'], 'OPTIMAL', run)
            self.assertEqual(run['model_sense'], 'max')
            self.assertEqual(run['values'], {'A': 0.0, 'B': 0.0, 'C': 1.0})
            self.assertAlmostEqual(run['objective'], 4.1)
            self.assertAlmostEqual(run['bound'], 4.1)
            self.assertAlmostEqual(run['objective_offset'], 0.35)
            verify_run(run, read_mps(source), source, root, None, native=True)
            self.assertEqual(run['verification'], 'PASS', run)

    @unittest.skipUnless(NATIVE, 'Install optional ortools to run the native SAT solver')
    def test_default_mip_tolerance_is_not_a_substitute_for_original_row_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'sensitive.mps'
            source.write_text("""NAME sensitive
ROWS
 N COST
 E choose
 G minimum
COLUMNS
 x COST 2.5 choose 1
 x minimum 0.5
 y COST 3.75 choose 1
 y minimum 1
RHS
 rhs choose 1 minimum 0.5000001
BOUNDS
 BV bounds x
 BV bounds y
ENDATA
""")
            run = solve_native_sat(source, root, seconds=10, workers=1)
            self.assertEqual(run['status'], 'OPTIMAL', run)
            verify_run(run, read_mps(source, prepare_minizinc=False), source, root, None, native=True)
            # 9.15 can select x under its default tolerance. Other versions may
            # return y directly. Only the latter satisfies the exact source.
            if run['objective'] == 2.5:
                self.assertEqual(run['verification'], 'FAIL')
                self.assertIn('minimum', run['verification_error'])
                self.assertIsNone(run['original_objective'])
            else:
                self.assertEqual((run['verification'], run['original_objective']), ('PASS', '15/4'))

    @unittest.skipUnless(NATIVE, 'Install optional ortools to run the native SAT solver')
    def test_infeasible_and_failed_imports_do_not_report_zero_solution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'test.mps'
            for mps, expected in (
                    ('NAME empty\nENDATA\n', 'ERROR'),
                    ('bad mps', 'ERROR'),
                    ('*SENSE:Maximize\n' + CHOICE.read_text(), 'ERROR'),
                    (CHOICE.read_text().replace('RHS1      ASSIGN               1',
                                                'RHS1      ASSIGN               4'), 'INFEASIBLE')):
                source.write_text(mps)
                run = solve_native_sat(source, root, seconds=15, workers=1)
                self.assertEqual(run['status'], expected, run)
                self.assertIsNone(run['values'])
                self.assertIsNone(run['objective'])
                self.assertIsNone(run['bound'])


if __name__ == '__main__':
    unittest.main()
