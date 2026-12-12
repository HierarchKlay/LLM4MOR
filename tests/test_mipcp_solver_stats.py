import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from mip_to_cp.runner import _read_events
from mip_to_cp.solver_stats import highs_stats, solver_stats


def comment(message):
    return {'type': 'comment', 'comment': '%% ' + message + '\n'}


def statistics(**items):
    return {'type': 'statistics', 'statistics': items}


class SolverStatsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.log = self.folder / 'solver.jsonl'

    def transcript(self, *events):
        self.log.write_text(''.join(json.dumps(event) + '\n' for event in events), encoding='utf-8')

    def test_highs_info_keeps_zero_suppresses_sentinels_and_unavailable(self):
        info = SimpleNamespace(valid=True, mip_node_count=0, simplex_iteration_count=-1,
                               mip_gap=float('inf'), max_integrality_violation=float('nan'),
                               max_primal_infeasibility=3e-9, primal_dual_integral=0.0)
        data = highs_stats(info, SimpleNamespace(getRunTime=lambda: 2.3))
        self.assertEqual(data, {'highs_runtime_seconds': 2.3, 'mip_node_count': 0,
                                'max_primal_infeasibility': 3e-9, 'primal_dual_integral': 0})
        info.valid = False
        self.assertEqual(highs_stats(info, SimpleNamespace()), {})
        self.assertEqual(solver_stats({'backend': 'HiGHS', 'seconds': 8.2}, self.folder), {})

    def test_new_and_archived_minizinc_runs_have_same_counters(self):
        self.transcript(
            statistics(flatIntVars=18, flatBoolConstraints=5, flatTime=0.1),
            comment("Initial optimization model 'mzn':"),
            comment("#Variables: 28'857 (#ints: 1 in objective)"),
            comment("Presolved optimization model 'mzn':"), comment("#Variables: 24'740"),
            comment('branches: 9999'), statistics(propagations=10, failures=12),
            comment('CpSolverResponse summary:'), comment('status: OPTIMAL'),
            comment('objective: 10'), comment('conflicts: 51'), comment('branches: 84089'),
            comment('propagations: 9121190'), comment('integer_propagations: 5816550'),
            comment('restarts: 0'), comment('lp_iterations: 4946'), comment('walltime: 75.9454'),
            comment('deterministic_time: 4e-08'), comment('gap_integral: 115.672'),
            statistics(nSolutions=26), statistics(propagations=14937740, solveTime=75.9454))
        run = dict(progress=[], method=None, bound=None, objective=None)
        _read_events(self.log, run, timed_out=False)
        expected = dict(flat_int_vars=18, flat_bool_constraints=5, flatten_seconds=0.1,
                        initial_variables=28857, presolved_variables=24740, conflicts=51,
                        branches=84089, propagations=9121190, integer_propagations=5816550,
                        restarts=0, lp_iterations=4946, walltime=75.9454, deterministic_time=4e-08,
                        gap_integral=115.672, n_solutions=26)
        self.assertEqual(run['solver_stats'], expected)
        self.assertEqual(solver_stats({}, self.folder), expected)
        self.log.unlink()
        self.assertEqual(solver_stats(run), expected)
        self.assertIsNone(run['objective'])  # Diagnostics never create incumbents or proofs.

    def test_archived_native_clipped_log_and_untrusted_fields(self):
        text = ("Initial satisfaction model 'm':\n#Variables: 1'340\n" + "a" * 500_000 +
                "\nCpSolverResponse summary:\nstatus: UNKNOWN\nconflicts: 0\n"
                "integers: -1\nbooleans: 12\nwalltime: 2.05\ngap_integral: nan\n"
                "branches: 3.3\nsecret: 12\n")
        (self.folder / 'solver.log').write_text(text)
        run = dict(numeric_mode='ortools_mip_scaling', directory='/ignore')
        self.assertEqual(solver_stats(run, self.folder),
                         dict(initial_variables=1340, conflicts=0, booleans=12, walltime=2.05))
        run['solver_stats'] = dict(mip_gap=True, branches=127, secret='secret', walltime=float('inf'))
        self.assertEqual(solver_stats(run, self.folder), {'branches': 127})

    def test_no_final_summary_and_damaged_transcript(self):
        self.transcript(statistics(flatBoolVars=17, flatIntConstraints=6),
                        statistics(propagations=2, failures=3), comment('conflicts: 6'))
        with self.log.open('ab') as out:
            out.write(b'\xff\ninvalid\n{"type":"statisti')
        self.assertEqual(solver_stats({}, self.folder), {'flat_bool_vars': 17, 'flat_int_constraints': 6})

    def test_symlinks_and_non_regular_files_are_not_read(self):
        self.transcript(statistics(flatIntVars=138))
        link = self.folder / 'group'
        link.mkdir()
        (link / 'solver.jsonl').symlink_to(self.log)
        self.assertEqual(solver_stats({}, link), {})
        (link / 'solver.jsonl').unlink()
        (link / 'solver.jsonl').mkdir()
        self.assertEqual(solver_stats({}, link), {})
        (self.folder / 'symlink').symlink_to(self.folder, target_is_directory=True)
        self.assertEqual(solver_stats({}, self.folder / 'symlink'), {})


if __name__ == '__main__':
    unittest.main()
