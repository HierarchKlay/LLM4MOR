"""CP-SAT parameter and log regression tests without external solvers."""

from contextlib import nullcontext
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from mip_to_cp import native_sat, runner


class CPLoggingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def run_mzn(self, *, actual=3, bound=99, **kwargs):
        events = [
            dict(type='comment', comment=f'%% Parameters: random_seed: 0 num_workers: {actual}\n'),
            dict(type='comment', comment='%%   first line\n%% second line\n'),
            dict(type='solution', time=4, output={'json': {'x': [123456789], '_objective': 100}}),
            dict(type='status', status='OPTIMAL_SOLUTION', time=7),
            dict(type='statistics', statistics={'nSolutions': 1, 'objectiveBound': bound}),
        ]

        def process(command, *, stdout, stderr, **kwargs):
            stdout.writelines((json.dumps(row) + '\n').encode() for row in events)
            stderr.write(b'driver warning')
            return nullcontext(SimpleNamespace(returncode=0))

        with patch.object(runner, '_configuration', return_value={'id': 'cp-sat'}), \
                patch.object(runner, '_driver_version', return_value='test'), \
                patch.object(runner.subprocess, 'Popen', side_effect=process):
            return runner.solve(self.folder, minizinc='minizinc', solver='cp-sat',
                                seconds=1, workers=3, **kwargs)

    def test_details_keep_raw_files_and_tolerance_does_not_certify_an_optimum(self):
        run = self.run_mzn(relative_gap=0.01, detailed_logs=True)
        params = run['command'][run['command'].index('--fzn-flags') + 1]
        self.assertEqual(run['command'][run['command'].index('-p') + 1], '3')
        for text in ['num_workers:3', 'absolute_gap_limit:0', 'relative_gap_limit:0.01',
                     'log_search_progress:true', 'log_subsolver_statistics:true']:
            self.assertIn(text, params)
        self.assertTrue(run['applied_options']['log_subsolver_statistics'])
        self.assertEqual(run['backend_num_workers'], 3)
        self.assertEqual(run['solver_status'], 'OPTIMAL_SOLUTION')
        self.assertEqual(run['status'], 'FEASIBLE')
        self.assertTrue(run['gap_termination'])
        self.assertNotIn('proof_seconds', run)
        self.assertEqual((run['objective'], run['bound']), (100, 99))
        self.assertIn('123456789', (self.folder / 'solver.jsonl').read_text())
        self.assertEqual((self.folder / 'solver.stderr').read_bytes(), b'driver warning')
        log = (self.folder / 'solver.log').read_text()
        self.assertIn('  first line\nsecond line', log)
        self.assertNotIn('123456789', log)

    def test_missing_bound_is_not_filled_and_equal_bound_is_conservative(self):
        for bound in (None, 100):
            run = self.run_mzn(relative_gap=0.01, bound=bound)
            self.assertEqual((run['status'], run['bound']), ('FEASIBLE', bound))
            self.assertNotIn('proof_seconds', run)

    def test_strict_default_and_observed_worker_mismatch(self):
        run = self.run_mzn(bound=None)
        self.assertEqual((run['status'], run['bound'], run['proof_seconds']), ('OPTIMAL', 100, .007))
        self.assertFalse(run['applied_options']['log_subsolver_statistics'])
        self.assertFalse((self.folder / 'solver.log').exists())
        run = self.run_mzn(actual=8)
        self.assertEqual((run['status'], run['backend_num_workers']), ('ERROR', 8))
        self.assertIsNone(run['values'])
        self.assertNotIn('proof_seconds', run)

    def test_native_status_and_bound(self):
        response = SimpleNamespace(variable_value=[1], objective_value=100, best_objective_bound=99,
                                   HasField=lambda _: True)
        solver = SimpleNamespace(status=lambda: SimpleNamespace(name='OPTIMAL'), status_string=lambda: '',
                                 has_solution=lambda: True, response=lambda: response)
        model = SimpleNamespace(num_variables=lambda: 1, var_name=lambda _: 'x')
        for gap, expected in [(0, 'OPTIMAL'), (0.01, 'FEASIBLE')]:
            run = native_sat._empty()
            run['applied_options']['relative_gap_limit'] = gap
            native_sat._collect(run, model, solver)
            self.assertEqual((run['status'], run['solver_status'], run['bound']), (expected, 'OPTIMAL', 99))
            self.assertEqual(bool(run.get('gap_termination')), bool(gap))

    def test_native_worker_receives_parameters_and_checks_logged_count(self):
        def process(command, *, stdout, **kwargs):
            self.assertEqual(command[-2:], ['0.01', '1'])
            stdout.write(b'Parameters: num_workers: 8\n')
            Path(command[-6]).write_text(json.dumps({'status': 'FEASIBLE'}))
            return SimpleNamespace(returncode=0)

        with patch.object(native_sat.importlib.util, 'find_spec', return_value=True), \
                patch.object(native_sat.subprocess, 'run', side_effect=process):
            run = native_sat.solve_native_sat(self.folder / 'input.mps', self.folder, workers=3,
                                              seconds=1, relative_gap=.01, detailed_logs=True)
        self.assertEqual((run['status'], run['backend_num_workers']), ('ERROR', 8))

    def test_invalid_gap_rejected_before_invoking_either_solver(self):
        for gap in (-1, 1, float('nan'), True):
            opts = dict(seconds=1, workers=1, relative_gap=gap)
            self.assertEqual(runner.solve(self.folder, minizinc='unused', solver='cp-sat', **opts)['status'],
                             'ERROR')
            self.assertEqual(native_sat.solve_native_sat(self.folder / 'unused', self.folder, **opts)['status'],
                             'ERROR')


if __name__ == '__main__':
    unittest.main()
