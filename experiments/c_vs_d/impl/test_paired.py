"""Synthetic records only. No transport, solvers or benchmark runs."""
import csv
from io import StringIO
import json
from pathlib import Path
import unittest

from paired import analyze, csv_text


def result(proof=None, objective=None, bound=None, elapsed=12, *, sense='min',
           kind='feasible_set', changed=True, reported=False):
    if proof == 'OPTIMAL':
        bound = objective
    status = proof or ('FEASIBLE' if objective is not None else 'UNKNOWN')
    run = dict(status=status, seconds=elapsed, kind=kind, model_changed=changed,
               verification='PASS' if objective is not None else 'NO_SOLUTION',
               original_objective=objective, original_bound=bound,
               performance=dict(sense=sense, limit_seconds=300, checkpoints=[]))
    for t in (60, 300):
        known = elapsed <= t
        state = 'solver_reported' if reported else 'verified'
        run['performance']['checkpoints'].append(dict(
            seconds=t, proof_status=proof if known else None,
            incumbent_status=state if known and objective is not None else 'no_incumbent',
            original_objective=objective if known else None, original_bound=bound if known else None))
    return run


def case(c, name='demo'):
    return dict(instance=name, tier='P3', matrix={'sense': c['performance']['sense']}, C=c)


def record(*attempts):
    return {'valid': True, 'attempts': list(attempts)}


def pair(c, d, t=300):
    return analyze([case(c)], {('D', 'demo'): record(d)})[str(t)]['rows']['demo']


class PairedTest(unittest.TestCase):
    def test_pending_not_ready_failures_and_conflicts_arent_losses(self):
        original = result('OPTIMAL', '0')
        cases = [case(original, name) for name in ('wait', 'missing', 'bad', 'clash', 'done')]
        reports = {('D0', 'wait'): record(original),
                   ('D', 'bad'): {'reason': 'local diagnostic'},
                   ('D', 'clash'): dict(valid=False, attempts=[dict(result(), contradiction='failed')]),
                   ('D', 'done'): record(result('OPTIMAL', '0'))}
        block = analyze(cases, reports, {'wait'})['300']
        s = block['summary']
        self.assertEqual(s['planned'], 5)
        self.assertEqual([s[k] for k in ('pending', 'not_ready', 'failed', 'conflict', 'paired')], [1]*5)
        self.assertEqual((s['both'], s['C_only'], s['D_only'], s['neither']), (1, 0, 0, 0))
        self.assertEqual(s['C_proved'], 1)
        self.assertNotIn('local diagnostic', json.dumps(block))

    def test_checkpoint_timing_is_not_terminal_or_llm_time(self):
        c = dict(result('OPTIMAL', '3', elapsed=45), proof_seconds=40, generation_seconds=121)
        d = result('OPTIMAL', '3', elapsed=120)
        early, end = (pair(c, d, t) for t in (60, 300))
        self.assertEqual(early['code'], 'C_only')
        self.assertIsNone(early['D_over_C'])
        self.assertIsNone(early['D']['objective'])
        self.assertEqual((end['code'], end['time_winner'], end['D_over_C']), ('both', 'C', 3))
        self.assertIsNone(pair(c, result('OPTIMAL', '3', elapsed=0))['D_over_C'])
        self.assertEqual(pair(c, result('OPTIMAL', '3', elapsed=301))['code'], 'C_only')

    def test_only_current_last_candidate_and_nonzero_proof_times(self):
        cases = [case(result('OPTIMAL', '5', elapsed=10)), case(result('INFEASIBLE'), 'inf')]
        reports = {('D', 'demo'): record(result('OPTIMAL', '5', elapsed=1),
                                          result('OPTIMAL', '5', elapsed=40)),
                   ('D', 'inf'): record(result('INFEASIBLE', elapsed=3))}
        s = analyze(cases, reports)['300']['summary']
        self.assertEqual((s['both_optimal'], s['both_infeasible']), (1, 1))
        self.assertEqual((s['C_faster'], s['D_faster'], s['matched_times']), (1, 1, 2))
        self.assertAlmostEqual(s['geomean_D_over_C'], 1)

    def test_one_sided_proofs_separate_infeasibility(self):
        cases = [case(result()), case(result('OPTIMAL', '0'), 'solved')]
        reports = {('D', 'demo'): record(result('INFEASIBLE')), ('D', 'solved'): record(result())}
        s = analyze(cases, reports)['300']['summary']
        self.assertEqual((s['C_only_optimal'], s['D_only_infeasible']), (1, 1))
        self.assertEqual(s['matched_times'], 0)
        self.assertIsNone(s['geomean_D_over_C'])

    def test_fractional_and_maximize_neither_finished(self):
        c = result(objective='4/3', bound='5/3', sense='max')
        d = result(objective='1.25', bound='2', sense='max')
        row = pair(c, d)
        self.assertEqual(row['code'], 'neither')
        self.assertEqual(row['C']['gap'], .25)
        self.assertEqual([row[k + '_winner'] for k in ('objective', 'bound', 'gap')], ['C']*3)
        a, b = str(2**60), str(2**60 + 1)
        self.assertEqual(pair(result(objective=a), result(objective=b))['objective_winner'], 'C')
        zero = pair(result(objective='0', bound='-1'), result(objective='1', bound='0'))
        self.assertEqual((zero['C']['gap'], zero['gap_winner'], zero['bound_winner']), (1, 'tie', 'D'))

    def test_unverified_primal_is_only_reported(self):
        c = result(objective='-4', bound='-5', reported=True)
        d = result(objective='-2', bound='-6')
        row = pair(c, d)
        self.assertEqual(row['reported_winner'], 'C')
        self.assertIsNone(row['objective_winner'])
        self.assertIsNone(row['C']['gap'])
        self.assertIsNone(row['gap_winner'])
        self.assertEqual(row['bound_winner'], 'C')
        s = analyze([case(c)], {('D', 'demo'): record(d)})['300']['summary']
        self.assertEqual(s['neither_objective']['unranked'], 1)
        self.assertEqual(s['neither_reported']['C'], 1)
        self.assertEqual(s['neither_bound']['C'], 1)
        self.assertEqual(s['neither_verified']['D_only'], 1)

    def test_exact_objective_conflicts_and_dual_tolerance(self):
        c = result('OPTIMAL', '1')
        for d in [result('INFEASIBLE'), result('OPTIMAL', '1.0000001'),
                  result(objective='0'), result(bound='1.000002')]:
            with self.subTest(d=d):
                self.assertEqual(pair(c, d)['code'], 'conflict')
        self.assertEqual(pair(c, result(bound='1.0000001'))['code'], 'C_only')

    def test_incompatible_record_is_excluded(self):
        c = result('OPTIMAL', '1')
        for d in [dict(c, verification='FAIL'), dict(c, gap_limited=True),
                  dict(c, official_checker={'accepted': False}), dict(c, inherited_from='A'),
                  dict(c, proof_seconds=310), dict(c, performance={}),
                  dict(c, performance=dict(c['performance'], limit_seconds=600)),
                  result('OPTIMAL', '1', sense='max')]:
            with self.subTest(d=d):
                self.assertEqual(pair(c, d)['code'], 'failed')

    def test_declarations_do_not_imply_change(self):
        c = result()
        self.assertEqual(pair(c, result(kind='optimality_only'))['stratum'], 'optimality_only')
        self.assertEqual(pair(c, result(changed=False))['stratum'], 'unchanged')
        self.assertEqual(pair(result(kind=None), c)['stratum'], 'unknown')
        self.assertEqual(pair(result(changed=None), c)['stratum'], 'unknown')
        self.assertEqual(pair(c, c)['stratum'], 'feasible_set')

    def test_stale_input_or_missing_proof_field_is_unranked(self):
        c = result('OPTIMAL', '1')
        d = result()
        del d['performance']['checkpoints'][0]['proof_status']
        self.assertEqual(pair(c, d, 60)['code'], 'failed')
        self.assertEqual(pair(c, d)['code'], 'C_only')
        fixed = dict(case(c), dzn_sha256='expected')
        for mismatch in [dict(dzn_sha256='other'), dict(instance='other'), dict(group='D0')]:
            current = {('D', 'demo'): dict(record(c), **mismatch)}
            self.assertEqual(analyze([fixed], current)['300']['summary']['failed'], 1)

    def test_csv_contains_both_observations_no_private_values(self):
        d = dict(result(objective='1/3'), justification='private note', api_key='private key')
        data = csv_text(analyze([case(result())], {('D', 'demo'): record(d)}))
        self.assertTrue(data.startswith('\ufeff'))
        self.assertNotIn('private', data)
        rows = list(csv.DictReader(StringIO(data[1:])))
        self.assertEqual([r['seconds'] for r in rows], ['60', '300'])
        self.assertEqual(rows[-1]['D_objective'], '1/3')

    def test_history_alone_cannot_create_d_results(self):
        fixed = json.loads(Path(__file__).with_name('cases.json').read_text(encoding='utf-8'))
        report = analyze(fixed, {})
        self.assertEqual(report['300']['summary']['paired'], 0)
        self.assertEqual(report['300']['summary']['pending'], len(fixed))
        self.assertIsNone(report['300']['summary']['geomean_D_over_C'])
        json.dumps(report, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
