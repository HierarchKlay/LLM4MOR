"""Solver diagnostic modes, proof semantics, affinity and artifact reuse."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from mip_to_cp.__main__ import execute, interface
from mip_to_cp.benchmark import compare_batch
from mip_to_cp.mip_baseline import solve_mip


EXAMPLE = Path(__file__).resolve().parents[1] / 'example' / 'mip_to_cp'
TOY = EXAMPLE / 'toy'
HIGH = bool(importlib.util.find_spec('highspy'))
MZN = os.environ.get('LLM4MOR_MINIZINC', 'minizinc')


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.args = ['batch', str(TOY / 'index.csv'), str(TOY), '--scope', 'collection',
                     '--limit', '2', '--seconds', '15', '--candidate', str(EXAMPLE / 'feasible_set.json')]

    def batch(self, name, *flags):
        dest = self.root / name
        opts = interface().parse_args(self.args + ['--output', str(dest), *flags])
        self.assertEqual(execute(opts), 0)
        return json.loads((dest / 'batch.json').read_text())

    def test_invalid_gap_not_written(self):
        for gap in ('1', '-0.5', 'nan', 'inf'):
            with self.subTest(gap=gap), self.assertRaisesRegex(ValueError, 'relative-gap'):
                self.batch('unused', '--relative-gap', gap)
            self.assertFalse((self.root / 'unused').exists())

    @unittest.skipUnless(HIGH, 'requires highspy')
    def test_native_log_and_exact_default(self):
        for detail in (False, True):
            directory = self.root / str(detail)
            result = solve_mip(EXAMPLE / 'choice.mps', directory, seconds=10, workers=1,
                               relative_gap=0.01 if detail else 0, detailed_logs=detail)
            self.assertEqual(result['status'], 'FEASIBLE' if detail else 'OPTIMAL', result)
            self.assertEqual(result.get('gap_termination', False), detail)
            self.assertEqual(result['solver_status'], 'kOptimal')
            self.assertIn('HiGHS', (directory / 'highs.log').read_text())
            if detail:
                self.assertEqual(result['applied_options']['log_dev_level'], 3)
                self.assertEqual(result['applied_options']['mip_report_level'], 2)

    @unittest.skipUnless(HIGH and shutil.which(MZN), 'requires HiGHS and MiniZinc')
    def test_gap_and_log_reuse(self):
        flags = ['--relative-gap', '0.01', '--detailed-logs']
        first = self.batch('old', *flags)
        self.assertEqual(first['verified_gap_returns'], dict(A=2, B=2, C=2))
        self.assertEqual(first['primary_comparison']['matched_optimal_pairs'], 0)
        analysis = compare_batch(first['cases'])
        self.assertEqual(analysis['capped'], 0)
        self.assertEqual(analysis['issues'], {'positive_gap': 2})
        reuse = ['--reuse-from', str(self.root / 'old')]
        second = self.batch('new', *flags, *reuse)
        self.assertEqual(second['reused_counts'], dict(A=2, B=2))
        for group, logfile in (('A-native', 'highs.log'), ('B-linear', 'solver.log')):
            log = Path('toy-01', group, logfile)
            self.assertTrue((self.root / 'old' / log).stat().st_size)
            self.assertEqual((self.root / 'old' / log).read_bytes(), (self.root / 'new' / log).read_bytes())
        for name, other in [('strict', ['--detailed-logs']), ('standard', flags[:-1])]:
            self.assertEqual(self.batch(name, *reuse, *other)['reused_counts'], dict(A=0, B=0))

    @unittest.skipUnless(HIGH and shutil.which(MZN) and hasattr(os, 'sched_getaffinity')
                         and len(os.sched_getaffinity(0)) >= 2, 'needs Linux, two CPUs and both solvers')
    def test_pinned_case_protocol_and_parent_mask(self):
        parent = os.sched_getaffinity(0)
        slots = [(i,) for i in sorted(parent)[:2]]
        with patch('mip_to_cp.affinity.cpu_slots', return_value=slots) as plan:
            report = self.batch('bound', '--pin-cores', '--jobs', '2')
        plan.assert_called_once_with(2, 1)
        self.assertEqual(os.sched_getaffinity(0), parent)
        cases = report['cases']
        self.assertEqual([r['protocol']['assigned_cpus'] for r in cases], list(map(list, slots)))
        self.assertTrue(all(r['protocol']['environment']['available_logical_cpus'] == 1 for r in cases))
        self.assertEqual(report['primary_comparison']['matched_optimal_pairs'], 2)
