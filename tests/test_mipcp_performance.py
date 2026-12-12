import unittest

from mip_to_cp.performance import annotate_performance, primary_comparison, summarize_performance, summarize_primary


class PerformanceTests(unittest.TestCase):
    def metrics(self, run, sense='min', cuts=(5, 10, 15), limit=15, scale=2):
        annotate_performance(run, objective_scale=scale, limit_seconds=limit, checkpoints=cuts, sense=sense)
        return run['performance']

    def test_timed_verified_x_and_delayed_proof(self):
        data = dict(status='OPTIMAL', verification='PASS', seconds=12.1, progress_complete=True,
                    original_bound='5/2', original_objective='5/2', proof_seconds=9.5,
                    progress=[{'seconds': 2, 'objective': 18, 'bound': -1},
                              {'seconds': 6, 'objective': 5, 'final_incumbent': True}])
        metrics = self.metrics(data)
        a, b, c = metrics['checkpoints']
        self.assertEqual((metrics['first_solution_seconds'], metrics['first_solution_timing']), (2, 'observed'))
        self.assertEqual((a['original_objective'], a['original_bound'], a['incumbent_status']),
                         ('9', '-1/2', 'solver_reported'))
        self.assertIsNone(a['proof_status'])
        self.assertEqual((b['incumbent_status'], b['original_objective'], b['original_bound'], b['proof_status']),
                         ('verified', '5/2', '5/2', 'OPTIMAL'))
        self.assertEqual(c['original_objective'], b['original_objective'])

    def test_timeout_without_solution_and_over_budget_final(self):
        no_solution = self.metrics(dict(status='UNKNOWN', verification='NO_SOLUTION', seconds=15.2,
                                         original_bound='12', objective=12345))
        self.assertEqual(no_solution['first_solution_timing'], 'no_incumbent_by_budget')
        last = no_solution['checkpoints'][-1]
        self.assertEqual((last['incumbent_status'], last['original_objective'], last['original_bound']),
                         ('no_incumbent', None, None))
        late = self.metrics(dict(status='OPTIMAL', verification='PASS', seconds=15.2, original_objective='5',
                                 original_bound='5', first_solution_seconds=15.01, progress_complete=True,
                                 progress=[{'seconds': 15.01, 'objective': 10, 'final_incumbent': True}]))
        self.assertIsNone(late['first_solution_seconds'])
        self.assertIsNone(late['checkpoints'][-1]['proof_status'])
        self.assertEqual(late['checkpoints'][-1]['incumbent_status'], 'no_incumbent')

    def test_absent_timestamps_do_not_backdate_verified_solution(self):
        result = self.metrics(dict(status='FEASIBLE', verification='PASS', seconds=10.5,
                                   original_bound='0', original_objective='5'))
        self.assertEqual(result['first_solution_timing'], 'upper_bound_only')
        self.assertIsNone(result['first_solution_seconds'])
        self.assertEqual(result['first_solution_upper_bound_seconds'], 10.5)
        self.assertEqual([s['incumbent_status'] for s in result['checkpoints']],
                         ['unobserved', 'unobserved', 'verified'])
        for key, value in [('verification', 'FAIL'), ('contradiction', 'diagnostic'),
                           ('reference_comparison', {'status': 'CONTRADICTION'}), ('audit', {'status': 'FAIL'})]:
            data = dict(status='FEASIBLE', verification='PASS', seconds=1,
                        original_objective='2', progress=[{'seconds': 0.5, 'objective': 4}])
            data[key] = value
            failed = self.metrics(data)
            self.assertEqual(failed['first_solution_timing'], 'excluded')
            self.assertTrue(all(s['incumbent_status'] == 'excluded' and s['original_objective'] is None
                                for s in failed['checkpoints']))

    def test_missing_batch_and_solver_error_are_never_timeouts(self):
        for rows in ([], [{'status': 'MISSING_INPUT'}]):
            summary = summarize_performance(rows, checkpoints=[5, 10])
            self.assertEqual([s['seconds'] for s in summary['checkpoints']], [5, 10])
            self.assertEqual(summary['checkpoints'][0]['groups']['A']['no_record'], len(rows))
            self.assertEqual(summary['checkpoints'][1]['pairs']['B_C']['unranked'], len(rows))
        failed = self.metrics(dict(status='ERROR', seconds=1, verification='NO_SOLUTION', progress_complete=True))
        self.assertEqual(failed['first_solution_timing'], 'excluded')
        self.assertTrue(all(s['incumbent_status'] == 'excluded' for s in failed['checkpoints']))

    def test_batch_ranks_verified_max_values_and_reports_denominators(self):
        def group(value, when=1, matched=True):
            result = dict(status='FEASIBLE', verification='PASS', original_objective=str(value), seconds=10,
                          progress_complete=True, progress=[{'seconds': when, 'objective': value,
                                                            'final_incumbent': matched}])
            self.metrics(result, sense='max', limit=5, scale=1)
            return result

        rows = [{'A': group(1), 'B': group(2), 'C': group(2)},
                {'A': group(3), 'B': group(2, when=6), 'C': group(4, matched=False)}, {}]
        summary = summarize_performance(rows)
        self.assertEqual(summary['selected_cases'], 3)
        at = summary['checkpoints'][0]
        self.assertEqual(at['pairs']['A_B']['right_better'], 1)
        self.assertEqual(at['pairs']['A_B']['left_only_verified'], 1)
        self.assertEqual(at['pairs']['B_C']['tie'], 1)
        self.assertEqual(at['pairs']['A_C']['unranked'], 2)
        self.assertEqual(at['reported_pairs']['A_C']['right_better'], 2)
        self.assertEqual(at['reported_pairs']['A_C']['unranked'], 1)
        self.assertEqual(at['groups']['C']['no_record'], 1)
        self.assertEqual(at['groups']['C']['solver_reported'], 1)
        for pair in at['pairs'].values():
            self.assertEqual(sum(pair.values()), 3)

    def test_route_excludes_missing_costs_and_reports_baseline_reuse(self):
        missing_cost = {'primary_comparison': {'outcome': 'C_faster'}, 'C': {'model_changed': False}}
        self.assertIsNone(summarize_primary([missing_cost])['C_route_faster_fraction_of_matched'])
        rows = [missing_cost, {'primary_comparison': {'outcome': 'C_faster', 'A_over_C_route_time': 2}}]
        summary = summarize_primary(rows)
        self.assertEqual(summary['C_unchanged_models'], 1)
        self.assertEqual(summary['C_route_faster'], 1)
        self.assertEqual(summary['C_route_faster_fraction_of_matched'], 1)
        self.assertEqual(summary['C_route_faster_fraction_of_selected'], 0.5)

    def test_primary_includes_repair_and_conversion_costs_and_censoring(self):
        def checked(t):
            group = dict(status='OPTIMAL', verification='PASS', original_objective='5/2', seconds=t)
            self.metrics(group)
            return group

        report = dict(groups={'A': checked(8), 'C': checked(4)}, read_seconds=1,
                      translation_seconds=0.25, candidate_generation_seconds=3,
                      attempts=[dict(seconds=1.75), dict(seconds=4)], candidate_source='live_llm')
        faster = primary_comparison(report)
        self.assertEqual(faster['outcome'], 'C_faster')
        self.assertEqual(faster['A_over_C_wall_time'], 2)
        self.assertEqual(faster['candidate_route_seconds'], 10)
        self.assertEqual(faster['A_over_C_route_time'], 0.8)
        report['fzn_preparation_seconds'] = None
        self.assertNotIn('A_over_C_route_time', primary_comparison(report))
        report['groups']['A'] = checked(15.1)
        censored = primary_comparison(report)
        self.assertEqual(censored['outcome'], 'C_only_optimal')
        self.assertNotIn('A_over_C_wall_time', censored)
        rows = [{'primary_comparison': faster}, {'primary_comparison': censored}, {'status':'MISSING_INPUT'}]
        summary = summarize_primary(rows)
        self.assertEqual(summary['C_faster_fraction_of_selected'], 1/3)
        self.assertEqual(summary['C_faster_fraction_of_matched'], 1)
        self.assertEqual(summary['route_matched_pairs'], 1)
        self.assertEqual(summary['C_route_faster'], 0)
        self.assertEqual(summary['C_route_faster_fraction_of_matched'], 0)
        self.assertEqual(summary['C_route_faster_fraction_of_selected'], 0)
        report['groups']['C']['verification'] = 'FAIL'
        self.assertEqual(primary_comparison(report)['outcome'], 'excluded')


if __name__ == '__main__':
    unittest.main()
