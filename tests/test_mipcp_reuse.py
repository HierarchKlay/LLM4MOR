"""History reuse is optional and independent for A, B and frozen model C."""
from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mip_to_cp.__main__ import execute, interface
from mip_to_cp.benchmark import compare_batch
from mip_to_cp.web import Dashboard


EXAMPLE = Path(__file__).resolve().parents[1] / 'example' / 'mip_to_cp'


def highs(*args, **kwargs):
    return dict(backend='HiGHS', version='1.16', status='OPTIMAL', objective=2.5, bound=2.5, progress=[],
                values={'A': 1, 'B': 0, 'C': 0}, seconds=4, applied_options=dict(
                    threads=kwargs['workers'], random_seed=kwargs['seed'], mip_rel_gap=0, mip_abs_gap=0))


def cp(folder, **kwargs):
    (folder / 'model.fzn').write_text('fake flattened model')
    (folder / 'solver.jsonl').write_text('fake log')
    return dict(solver_id='cp-sat', solver_version='9', minizinc_version='2', status='OPTIMAL',
                objective=10, bound=10, values=[1, 0, 0], seconds=2, progress=[], flatten_seconds=.2,
                applied_options=dict(num_workers=kwargs['workers'], random_seed=kwargs['seed'],
                                     cp_search=kwargs['cp_search'], time_limit_ms=kwargs['seconds'] * 1000,
                                     relative_gap_limit=0, absolute_gap_limit=0))


class ReuseTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.work = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.app = Dashboard(self.work)
        self.old = self.app.runs / 'prior'
        self.source = self.work / 'choice.MPS'
        shutil.copyfile(EXAMPLE / 'choice.mps', self.source)
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.dict('os.environ', {'MIPLIB_SOLCHECKER': ''}))
        stack.enter_context(patch.dict(sys.modules, {'highspy': SimpleNamespace(
            Highs=lambda: SimpleNamespace(version=lambda: '1.16'))}))
        stack.enter_context(patch('mip_to_cp.reuse._configuration', return_value={'id':'cp-sat', 'version':'9'}))
        stack.enter_context(patch('mip_to_cp.reuse._driver_version', return_value='2'))
        self.a = stack.enter_context(patch('mip_to_cp.experiment.solve_mip', side_effect=highs))
        self.b = stack.enter_context(patch('mip_to_cp.experiment.solve', side_effect=cp))
        self.first = self.invoke('prior')
        self.assertEqual(self.first['instance'], 'choice')
        self.a.reset_mock()
        self.b.reset_mock()

    def invoke(self, name, *flags):
        dest = self.app.runs / name
        args = interface().parse_args(['run', str(self.source), '--output', str(dest), *map(str, flags)])
        self.assertEqual(execute(args), 0)
        self.assertFalse((dest / 'baselines.json').exists())
        return json.loads((dest / 'report.json').read_text())

    def save_first(self):
        (self.old / 'report.json').write_text(json.dumps(self.first))

    def test_failed_c_and_prior_serial_are_usable_and_rechecked(self):
        self.first.update(status='ERROR')
        self.first['groups']['C'] = dict(status='ERROR')
        self.first['protocol'].pop('jobs')
        self.first['groups']['A']['reference_comparison'] = {'status':'MATCH'}
        self.save_first()
        with patch('mip_to_cp.experiment.check_original', return_value=dict(
                accepted=True, diagnostic='checked', returncode=0)) as checker:
            report = self.invoke('new', '--reuse-from', self.old, '--checker', 'fixture',
                                 '--checkpoints', 1, 10, '--candidate', EXAMPLE / 'feasible_set.json')
        self.assertEqual(checker.call_count, 3)
        self.assertEqual((self.a.call_count, self.b.call_count), (0, 1))  # C still runs
        a, b, c = (report['groups'][k] for k in 'ABC')
        self.assertNotIn('reference_comparison', a)
        self.assertNotIn('reused_from', c)
        self.assertEqual(report['primary_comparison']['A_over_C_wall_time'], 2)
        self.assertEqual(a['reused_from']['jobs'], 1)
        self.assertEqual(b['reused_from']['run_id'], 'prior')
        self.assertEqual([s['seconds'] for s in a['performance']['checkpoints']], [1, 10, 600])
        self.assertEqual((self.app.runs / 'new/B-linear/model.fzn').read_text(), 'fake flattened model')
        self.assertEqual((self.app.runs / 'new/B-linear/solver.jsonl').read_text(), 'fake log')
        self.assertTrue(self.app.history()['runs'][0]['supports_reuse'])
        result = compare_batch([dict(instance='choice', A=a, C=c, protocol=dict(jobs=3))])
        obs = result['observations'][0]
        self.assertEqual((obs['A']['reused_from'], obs['A']['jobs'], obs['C']['jobs']), ('prior', 1, 3))

    def test_partial_snapshot_then_chained_provenance(self):
        (self.old / 'report.json').unlink()
        self.first['groups'].pop('B')
        self.first['protocol']['jobs'] = 4
        (self.old / 'baselines.json').write_text(json.dumps(self.first))
        (self.app.metadata / 'prior.json').write_text(json.dumps(dict(
            id='prior', created=1, total=1, completed=0, status='stopped')))
        state = self.app.history()['runs'][0]
        self.assertEqual((state['completed'], state['supports_reuse']), (0, True))
        report = self.invoke('second', '--reuse-from', self.old)
        self.assertIn('B', report['baseline_reuse']['misses'])
        report = self.invoke('third', '--reuse-from', self.app.runs / 'second')
        self.assertEqual((self.a.call_count, self.b.call_count), (0, 1))
        source = report['groups']['A']['reused_from']
        self.assertEqual((source['run_id'], source['via'], source['different_jobs']), ('prior','second',True))

    def test_incompatible_group_falls_back_without_affecting_other(self):
        for i, key in enumerate(('mip', 'seed', 'environment', 'solver', 'corrupt', 'reference', 'input')):
            with self.subTest(key=key):
                old = json.loads(json.dumps(self.first))
                if key == 'mip':
                    old['source_sha256'] = 'different'
                elif key == 'seed':
                    old['protocol']['seed'] = 7
                elif key == 'environment':
                    old['protocol']['environment']['arch'] = 'different'
                elif key == 'solver':
                    old['groups']['A']['version'] = '0'
                elif key == 'corrupt':
                    old['groups']['A']['seconds_counter'] = float('nan')
                elif key == 'reference':
                    old['groups']['A']['reference_comparison'] = dict(status='CONTRADICTION')
                elif key == 'input':
                    old['dzn_sha256'] = 'different'
                (self.old / 'report.json').write_text(json.dumps(old))
                report = self.invoke('test'+str(i), '--reuse-from', self.old)
                misses = report['baseline_reuse']['misses']
                self.assertEqual(set(misses), {'A','B'} if i < 3 else {'B'} if key == 'input' else {'A'})
        result = self.invoke('search', '--reuse-from', self.old, '--cp-search', 'default')
        self.assertIn('reused_from', result['groups']['A'])
        self.assertNotIn('reused_from', result['groups']['B'])

    def test_reject_wrong_old_solution_and_untrusted_fzn(self):
        (self.old / 'A-native/original.sol').write_text('=obj= 2.5\nA 0\nB 0\nC 0\n')
        (self.old / 'B-linear/model.fzn').write_text('changed')
        report = self.invoke('checked', '--reuse-from', self.old)
        self.assertEqual(set(report['baseline_reuse']['misses']), {'A','B'})
        self.assertEqual((self.a.call_count,self.b.call_count), (1,1))

    def test_explicit_selection_and_no_symlink_following(self):
        report = self.invoke('fresh')
        self.assertNotIn('baseline_reuse', report)
        self.assertEqual((self.a.call_count,self.b.call_count), (1,1))
        batch = self.app.runs / 'batch'
        batch.mkdir()
        (batch / 'batch.json').write_text('{"cases":[]}')
        (batch / 'choice').symlink_to(self.old, target_is_directory=True)
        report = self.invoke('rejected', '--reuse-from', batch)
        self.assertEqual(set(report['baseline_reuse']['misses']), {'A','B'})
        (batch / 'choice').unlink()
        shutil.copytree(self.old, batch / 'choice')
        report = self.invoke('valid', '--reuse-from', batch)
        self.assertFalse(report['baseline_reuse']['misses'])

    def test_no_solution_and_infeasible_do_not_invent_incumbents(self):
        for status in ('UNKNOWN', 'INFEASIBLE'):
            for group in self.first['groups'].values():
                group.update(status=status, objective=None, original_objective=None,
                             verification='NO_SOLUTION', bound=None, original_bound=None)
                group.pop('solution', None)
            self.save_first()
            report = self.invoke(status, '--reuse-from', self.old)
            self.assertEqual(report['groups']['A']['verification'], 'NO_SOLUTION')
            self.assertIsNone(report['groups']['A']['original_objective'])
            self.assertFalse(report['baseline_reuse']['misses'])

    def test_web_settings_and_safe_source(self):
        shutil.copytree(EXAMPLE, self.work / 'example/mip_to_cp')
        params = dict(scope='toy', names=['toy-01','toy-02'], mode='live', llm_model='local',
                      base_url='http://localhost:9999/v1', reuse_from='prior', jobs=2, llm_retries=4)
        command, _, _ = self.app._command(params, self.app.runs / 'new')
        args = interface().parse_args(command[command.index('mip_to_cp')+1:])
        self.assertEqual((args.jobs,args.llm_retries,args.reuse_from), (2,4,self.old))
        for change in (dict(jobs=True), dict(jobs=0), dict(jobs=33), dict(llm_retries=1.5),
                       dict(llm_retries=11), dict(reuse_from='../prior'), dict(reuse_from='missing')):
            with self.assertRaises(ValueError):
                self.app._command({**params,**change}, self.app.runs / 'new')
