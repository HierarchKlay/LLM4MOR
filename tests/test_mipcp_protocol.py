import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mip_to_cp.__main__ import execute, interface, summary
from mip_to_cp.protocol import file_hash, frozen_candidate


EXAMPLE = Path(__file__).resolve().parents[1] / 'example' / 'mip_to_cp'


class ProtocolTests(unittest.TestCase):
    def test_primary_defaults_and_invalid_group_selections(self):
        base = ['run', str(EXAMPLE / 'choice.mps'), '--output', 'unused']
        args = interface().parse_args(base)
        self.assertEqual((args.seconds, args.repairs, args.matrix_context), (600, 1, 'summary'))
        for flags in (['--skip-linear'], ['--matrix-context', 'mps'],
                      ['--live', '--skip-linear', '--matrix-context', 'fzn']):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                execute(interface().parse_args(base + flags))

    def test_invalid_resources_rejected_before_any_solver(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = ['run', str(EXAMPLE / 'choice.mps'), '--output', str(Path(tmp) / 'never')]
            for flags in (['--seed', '-1'], ['--seed', '2147483648'], ['--checkpoints', 'nan'],
                          ['--seconds', '10', '--checkpoints', '11']):
                with self.subTest(flags=flags), self.assertRaises(ValueError):
                    execute(interface().parse_args(base + flags))

    def test_freeze_previous_model_and_preserve_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            linear = root / 'B-linear'
            linear.mkdir()
            (linear / 'instance.dzn').write_text('n=3;\n')
            (linear / 'model.mzn').write_text('baseline\n')
            trial = root / 'C-structured' / 'run-002'
            trial.mkdir(parents=True)
            (trial / 'instance.dzn').write_bytes((linear / 'instance.dzn').read_bytes())
            candidate = json.loads((EXAMPLE / 'optimality_only.json').read_text())
            (trial / 'model.mzn').write_text(candidate['model'])
            selected = dict(kind=candidate['kind'], justification=candidate['justification'],
                            directory='C-structured/run-002')
            prior = dict(source_sha256='same-input', groups={'C': selected}, input_mode='reference_allowed',
                         evidence=[{'source': 'template.mod'}], candidate_source='live_llm',
                         candidate_generation_seconds=12.5)
            report = root / 'report.json'
            report.write_text(json.dumps(prior))
            model, provenance = frozen_candidate(root, 'same-input', linear)
            self.assertEqual(model, candidate)
            self.assertEqual((provenance['input_mode'], provenance['generation_seconds']),
                             ('reference_allowed', 12.5))
            self.assertEqual(provenance['generation_evidence'], prior['evidence'])
            for edit, expected in (({'model_sha256': 'corrupted'}, 'SHA-256'),
                                   ({'directory': '../elsewhere'}, 'outside')):
                prior['groups']['C'] = dict(selected, **edit)
                report.write_text(json.dumps(prior))
                with self.assertRaisesRegex(ValueError, expected):
                    frozen_candidate(root, 'same-input', linear)
            prior['groups']['C'] = selected
            report.write_text(json.dumps(prior))
            (trial / 'instance.dzn').write_text('n=4;\n')
            with self.assertRaisesRegex(ValueError, 'instance.dzn'):
                frozen_candidate(root, 'same-input', linear)
            with self.assertRaisesRegex(ValueError, 'MPS'):
                frozen_candidate(root, 'wrong-input', linear)

    def test_run_and_replay_apply_identical_settings_to_all_engines(self):
        source = EXAMPLE / 'choice.mps'
        with tempfile.TemporaryDirectory() as tmp:
            old, new = (Path(tmp) / k for k in ('first', 'replayed'))
            common = ['--seed', '123', '--cp-search', 'default', '--workers', '3', '--seconds', '10',
                      '--checkpoints', '5', '2', '5']
            def no_solution(*args, **kwargs):
                return dict(status='UNKNOWN', diagnostic='no solution', objective=None,
                            values=None, seconds=10.02, bound=None)
            with patch('mip_to_cp.experiment.solve', side_effect=no_solution) as cp, \
                 patch('mip_to_cp.experiment.solve_mip', side_effect=no_solution) as native:
                for output, choice in ((old, ['--candidate', str(EXAMPLE / 'feasible_set.json')]),
                                       (new, ['--replay-from', str(old)])):
                    args = interface().parse_args(['run', str(source), '--output', str(output)] + common + choice)
                    self.assertEqual(execute(args), 0)
            self.assertEqual(cp.call_count, 4)
            self.assertEqual(native.call_count, 2)
            self.assertTrue(all(call.kwargs['cp_search'] == 'default' for call in cp.call_args_list))
            for call in [*cp.call_args_list, *native.call_args_list]:
                self.assertEqual((call.kwargs['seconds'], call.kwargs['workers'], call.kwargs['seed']),
                                 (10, 3, 123))
            data = json.loads((new / 'report.json').read_text())
            self.assertEqual(data['candidate_source'], 'frozen_run')
            self.assertEqual(data['candidate_generation_seconds'], 0)
            self.assertEqual(data['protocol']['checkpoints'], [2, 5, 10])
            self.assertEqual(file_hash(old / 'C-structured/run-001/model.mzn'), data['groups']['C']['model_sha256'])

    def test_wall_time_ratio_requires_proof_within_budget(self):
        def solved(seconds, proof):
            return dict(status='OPTIMAL', verification='PASS', original_objective='5/2', seconds=seconds,
                        performance={'checkpoints': [{'proof_status': proof}]})
        report = dict(status='COMPLETED', input_mode='blind', evidence=[], candidate_total_seconds=3,
                      groups=dict(A=solved(1, 'OPTIMAL'), B=solved(2, 'OPTIMAL'), C=solved(3, None)))
        row = summary(dict(instance='choice', tier='P1'), report)
        self.assertEqual(row['A_over_B_wall_time'], 0.5)
        self.assertNotIn('B_over_C_wall_time', row)
