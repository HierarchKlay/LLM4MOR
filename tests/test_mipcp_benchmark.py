"""Regression checks for post-run paired and coverage statistics."""

import json
import math
import unittest

from mip_to_cp.__main__ import summary
from mip_to_cp.benchmark import compare_batch, shifted_mean
from mip_to_cp.performance import annotate_performance, primary_comparison


def group(seconds, status='OPTIMAL', *, objective='5/2', limit=10, **kwargs):
    result = dict(status=status, seconds=seconds, verification='NO_SOLUTION')
    if status in ('OPTIMAL', 'FEASIBLE'):
        result.update(verification='PASS', original_objective=objective)
    result.update(kwargs)
    annotate_performance(result, objective_scale=1, limit_seconds=limit, checkpoints=[1], sense='min')
    return result


def row(name, a, c, **extra):
    return dict(instance=name, A=a, C=c, **extra)


class BenchmarkTests(unittest.TestCase):
    def test_sgm_shift_and_precision(self):
        self.assertAlmostEqual(shifted_mean([1, 7]), 3)
        self.assertAlmostEqual(shifted_mean([1, 7], 3), math.sqrt(40) - 3)
        self.assertAlmostEqual(shifted_mean([1e-12], 1e6) / 1e-12, 1)
        self.assertIsNone(shifted_mean([]))
        for value in (0, -1, math.inf, math.nan, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                shifted_mean([value])

    def test_paired_capped_and_profile_use_different_samples(self):
        rows = [
            row('C wins', group(6), group(2), B=group(.01)),
            row('A wins', group(2), group(4), B=group(.01, 'ERROR'), status='ERROR'),
            row('tie', group(4), group(4, objective='2.50')),
            row('A only', group(2), group(10, 'UNKNOWN')),
            row('C only', group(10, 'FEASIBLE'), group(3)),
            row('neither', group(10, 'FEASIBLE'), group(10, 'UNKNOWN')),
            row('API error', group(3), group(.001, 'ERROR')),
            dict(instance='missing', status='MISSING_INPUT'),
            dict(instance='unsupported', status='UNSUPPORTED'),
        ]
        report = compare_batch(rows)
        self.assertEqual((report['total'], report['matched'], report['capped']), (9, 3, 6))
        self.assertEqual(report['cap_seconds'], 10)
        self.assertEqual(report['profile']['total'], 9)
        self.assertEqual(report['both_unsolved'], 3)
        a, c = report['profile']['series']
        self.assertEqual(a['ratios'], [1, 1, 1, 1, 3])
        self.assertEqual(c['ratios'], [1, 1, 1, 2])
        self.assertEqual(compare_batch(rows, shift='10')['profile'], report['profile'])
        a, c = report['metrics']['A'], report['metrics']['C']
        self.assertEqual((a['solved'], c['solved'], a['fastest'], c['fastest']), (5, 4, 4, 3))
        self.assertEqual((a['median_seconds'], c['median_seconds']), (4, 4))
        self.assertAlmostEqual(a['paired_sgm'], (7 * 3 * 5) ** (1 / 3) - 1)
        self.assertAlmostEqual(c['paired_sgm'], (3 * 5 * 5) ** (1 / 3) - 1)
        self.assertAlmostEqual(report['paired_ratio'], a['paired_sgm'] / c['paired_sgm'])
        self.assertAlmostEqual(a['capped_sgm'], (7 * 3 * 5 * 3 * 11 * 11) ** (1 / 6) - 1)
        self.assertAlmostEqual(c['capped_sgm'], (3 * 5 * 5 * 11 * 4 * 11) ** (1 / 6) - 1)
        self.assertAlmostEqual(report['capped_ratio'], a['capped_sgm'] / c['capped_sgm'])
        json.dumps(report, allow_nan=False)

    def test_proof_must_be_in_budget_and_verified_at_final_checkpoint(self):
        before = group(10.1, proof_seconds=9.5)
        after = group(10.1)
        report = compare_batch([row('close', before, after)])
        self.assertEqual((report['matched'], report['capped']), (0, 1))
        self.assertEqual(report['metrics']['C']['solved'], 0)
        self.assertEqual(report['observations'][0]['A']['seconds'], 10.1)
        self.assertAlmostEqual(report['metrics']['A']['capped_sgm'], 10)
        self.assertAlmostEqual(report['metrics']['C']['capped_sgm'], 10)
        self.assertIsNone(report['paired_ratio'])

    def test_quarantine_uncertain_pair_without_awarding_one_sided_win(self):
        incomplete = group(2)
        incomplete['performance']['checkpoints'].pop()
        truncated = group(2)
        del truncated['performance']['checkpoints'][-1]['proof_status']
        rows = [row('conflict', group(3), group(2, objective='2.5000000000000000001')),
                row('partial history', group(3), incomplete),
                row('missing proof field', group(3), truncated),
                row('zero', group(0), group(2)),
                row('different limits', group(2), group(3, limit=20))]
        report = compare_batch(rows)
        self.assertEqual(report['issues'], dict(objective_conflict=1, no_checkpoint=2,
                                                missing_time=1, different_limits=1))
        self.assertEqual(report['both_unsolved'], len(rows))
        self.assertEqual((report['matched'], report['capped']), (0, 0))
        self.assertTrue(all(s['ratios'] == [] for s in report['profile']['series']))

    def test_bad_trials_are_not_treated_as_quick_solves_or_timeouts(self):
        for bad in (group(1, verification='FAIL'), group(1, audit={'status': 'FAIL'}),
                    group(1, contradiction='bound'), group(1, reference_comparison={'status': 'CONTRADICTION'}),
                    group(1, 'INFEASIBLE'), group(1, 'UNBOUNDED'), group(1, 'UNAVAILABLE')):
            with self.subTest(bad=bad):
                # Use the batch serializer, which can omit detailed failure diagnostics.
                report = dict(status='VALIDATION_FAILED', groups={'A': group(2), 'C': bad},
                              input_mode='blind', evidence=[])
                record = summary(dict(instance='trial', tier='P1'), report)
                result = compare_batch([record])
                self.assertEqual(result['metrics']['C']['solved'], 0)
                self.assertEqual(result['metrics']['A']['solved'], 1)
                self.assertEqual(result['capped'], 0)

    def test_route_charges_generation_and_all_attempts_once(self):
        a, c = group(4), group(2)
        report = dict(groups={'A': a, 'C': c}, read_seconds=.1, translation_seconds=.2,
                      candidate_generation_seconds=8, candidate_source='live_llm',
                      attempts=[{'seconds': 1}, c], excerpt_seconds=.3, fzn_preparation_seconds=.4)
        entry = row('repair', a, c, primary_comparison=primary_comparison(report),
                    candidate_generation_seconds=8, elapsed_seconds=100)
        self.assertAlmostEqual(compare_batch([entry])['paired_ratio'], 2)
        routed = compare_batch([entry], clock='route')
        self.assertAlmostEqual(routed['paired_ratio'], 4 / 12)
        self.assertEqual(routed['capped'], 0)
        self.assertIsNone(routed['capped_ratio'])
        self.assertEqual(routed['profile']['series'][1]['ratios'], [3])
        entry['primary_comparison']['candidate_route_seconds'] = None
        missing = compare_batch([entry], clock='route')
        self.assertEqual(missing['issues'], {'missing_time': 1})
        self.assertEqual(missing['both_unsolved'], 1)

    def test_other_pairs_filters_and_no_common_cap(self):
        rows = [row('one', group(6), group(3, kind='feasible_set'), B=group(1), tier='P1', subtier='P1a'),
                row('two', group(8, limit=20), group(2, limit=20, kind='optimality_only'),
                    B=group(2, limit=20), tier='P1', subtier='P1b')]
        mixed = compare_batch(rows, tier='P1')
        self.assertTrue(mixed['mixed_limits'])
        self.assertEqual((mixed['matched'], mixed['capped']), (2, 0))
        self.assertIsNone(mixed['cap_seconds'])
        self.assertAlmostEqual(compare_batch(rows, tier='P1a', pair='AB')['paired_ratio'], 6)
        self.assertAlmostEqual(compare_batch(rows, pair='BC', kind='feasible_set')['paired_ratio'], 1 / 3)
        self.assertAlmostEqual(compare_batch(rows, kind='optimality_only')['paired_ratio'], 4)
        empty = compare_batch(rows, tier='P1a', kind='optimality_only')
        self.assertEqual(empty['total'], 0)
        self.assertIsNone(empty['metrics']['A']['median_seconds'])
        self.assertIsNone(empty['paired_ratio'])
        self.assertIsNone(empty['capped_ratio'])
        json.dumps(empty, allow_nan=False)

    def test_reject_invalid_options(self):
        for args in (dict(pair='CA'), dict(pair='AB', kind='feasible_set'), dict(kind='raw'),
                     dict(pair='BC', clock='route'), dict(clock='cpu'), dict(shift='oops'),
                     dict(shift=None), dict(shift='NaN'), dict(shift='inf'), dict(shift=0),
                     dict(shift=-1), dict(shift='0.0000001'), dict(shift='1000001')):
            with self.subTest(args=args), self.assertRaises(ValueError):
                compare_batch([], **args)
