"""Synthetic records only. No transport, solvers or benchmark runs."""
import csv
from io import StringIO
import json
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


def extra(name='new'):
    return dict(instance=name, extra=True, tier='manual', matrix={'sense': 'min'},
                source_sha256='a' * 64, dzn_sha256='b' * 64)


def live(group, *attempts, name='new'):
    data = extra(name)
    return dict(record(*attempts), group=group, instance=name,
                sampling=dict(first_task_sha256='c' * 64, sha256='d' * 64),
                source_sha256=data['source_sha256'], dzn_sha256=data['dzn_sha256'],
                protocol=dict(clock='engine_input_wall', seconds=300, workers=1, seed=0,
                              context='matched', rel_gap=0, abs_gap=0, jobs=1))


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
        fixed = [case(result('OPTIMAL', '3')), case(result('INFEASIBLE'), 'another')]
        report = analyze(fixed, {})
        self.assertEqual(report['300']['summary']['paired'], 0)
        self.assertEqual(report['300']['summary']['pending'], len(fixed))
        self.assertIsNone(report['300']['summary']['geomean_D_over_C'])
        json.dumps(report, allow_nan=False)

    def test_manual_missing_side_is_not_a_win(self):
        checked = result('OPTIMAL', '1')
        # A prefilled C value cannot masquerade as a fresh manual C.
        item = dict(extra(), A=checked, C=checked)
        for existing, missing in [('', 'CD'), ('C', 'D'), ('D', 'C')]:
            reports = {(g, 'new'): live(g, checked) for g in existing}
            for block in analyze([item], reports, {'new'}).values():
                r, s = block['rows']['new'], block['summary']
                self.assertEqual((r['code'], s['pending'], s['paired']), ('pending', 1, 0))
                self.assertIsNone(r['D_over_C'])
                self.assertIsNone(r['time_winner'])
                for group in missing:
                    self.assertIn(group, r['reason'])
                    self.assertIsNone(r[group]['proof'])
                for group in existing:
                    self.assertEqual(r[group]['proof'], 'OPTIMAL')
                self.assertEqual(s['C_proved'] + s['D_proved'], 0)
            self.assertEqual(analyze([item], reports, {})['300']['summary']['not_ready'], 1)

    def test_manual_failure_blocks_pairing_even_if_other_side_is_valid(self):
        original = result('OPTIMAL', '7')
        for g in 'CD':
            for bad in ({'reason': 'local path'}, dict(live(g, original), valid=False),
                        live(g, dict(original, verification='FAIL')),
                        live(g, dict(original, infrastructure_error=True))):
                reports = {('C', 'new'): live('C', original), ('D', 'new'): live('D', original)}
                reports[g, 'new'] = bad
                block = analyze([extra()], reports)['300']
                row = block['rows']['new']
                self.assertEqual(row['code'], 'failed')
                self.assertIn(g, row['reason'])
                self.assertNotIn('local path', json.dumps(row))
                self.assertEqual(block['summary']['paired'], 0)
                self.assertEqual(analyze([extra()], {(g, 'new'): bad})['300']['summary']['failed'], 1)

    def test_manual_identity_and_clock_must_match(self):
        verified = result('OPTIMAL', '0')
        for group in 'CD':
            base = live(group, verified)
            for mismatch in [dict(group='D' if group == 'C' else 'C'), dict(instance='other'),
                             dict(source_sha256='wrong'), dict(dzn_sha256=None),
                             dict(protocol={}), dict(protocol=dict(base['protocol'], clock='solve_only')),
                             dict(protocol=dict(base['protocol'], seconds=60)),
                             dict(protocol=dict(base['protocol'], workers=8)),
                             dict(protocol=dict(base['protocol'], context='extended')),
                             dict(attempts=[dict(verified, seconds=301)]),
                             dict(attempts=[dict(verified, cp_started=False, highs_started=False)])]:
                with self.subTest(group=group, mismatch=mismatch):
                    reports = {(g, 'new'): live(g, verified) for g in 'CD'}
                    reports[group, 'new'] = dict(base, **mismatch)
                    row = analyze([extra()], reports)['300']['rows']['new']
                    self.assertEqual(row['code'], 'failed')
                    self.assertIsNone(row['time_winner'])
                    self.assertIsNone(row['D_over_C'])

    def test_manual_evidence_changes_prevent_pairing(self):
        for field in ('first_task_sha256', 'sha256'):
            reports={(g,'new'):live(g,result('OPTIMAL','8')) for g in 'CD'}
            reports['D','new']['sampling'][field]='e' * 64
            for block in analyze([extra()],reports).values():
                self.assertEqual(block['rows']['new']['code'],'failed')
                self.assertEqual(block['summary']['paired'],0)

    def test_manual_feasibility_conflict_excludes_even_early_snapshots(self):
        c = live('C', result('OPTIMAL', '8', elapsed=130))
        for d in [result('INFEASIBLE'), result('OPTIMAL', '7'), result(objective='6'),
                  result(bound='9'), dict(result(), contradiction=True)]:
            reports = {('C', 'new'): c, ('D', 'new'): live('D', d)}
            for block in analyze([extra()], reports).values():
                self.assertEqual(block['rows']['new']['code'], 'conflict')
                self.assertEqual(block['summary']['paired'], 0)
                self.assertIsNone(block['rows']['new']['objective_winner'])

    def test_mixed_cohorts_keep_separate_denominators(self):
        fixed = case(result('INFEASIBLE'))
        manual = extra()
        reports = {('C', 'demo'): live('C', result('OPTIMAL', '99'), name='demo'),
                   ('D', 'demo'): record(result()),
                   ('C', 'new'): live('C', result('INFEASIBLE'), result('OPTIMAL', '2', elapsed=80)),
                   ('D', 'new'): live('D', result('OPTIMAL', '2', elapsed=40))}
        report = analyze([fixed, manual, extra('later')], reports)
        early, end = report['60'], report['300']
        self.assertEqual(early['cohorts']['extra']['D_only'], 1)
        self.assertEqual(early['cohorts']['fixed']['C_only'], 1)
        self.assertEqual(end['rows']['new']['D_over_C'], 0.5)
        self.assertEqual(end['cohorts']['extra']['both'], 1)
        self.assertEqual(end['cohorts']['extra']['pending'], 1)
        self.assertEqual(end['cohorts']['fixed']['C_only_infeasible'], 1)
        self.assertEqual(end['summary']['paired'], 2)
        for block in report.values():
            for name in ('planned', 'paired', 'pending', 'C_proved', 'D_proved'):
                self.assertEqual(block['summary'][name], sum(s[name] for s in block['cohorts'].values()))
        data = csv_text(report)
        self.assertEqual({(r['instance'], r['cohort']) for r in csv.DictReader(StringIO(data[1:]))},
                         {('demo', 'fixed'), ('new', 'extra'), ('later', 'extra')})
        json.dumps(report, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
