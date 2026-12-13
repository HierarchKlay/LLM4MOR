import csv
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from mip_to_cp.__main__ import interface
from mip_to_cp.web import Dashboard, make_server


class DashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.repo = self.work / 'project'
        self.repo.mkdir()
        data = self.work / 'data' / 'miplib2017'
        index = data / 'index' / 'MIPLIB2017_index.csv'
        self.instances = data / 'instances'
        index.parent.mkdir(parents=True)
        self.instances.mkdir()
        (self.instances / 'choice.mps').touch()
        fields = ['实例', 'Benchmark_v2', '有建模源码或同族模板', '可由AMPL读取', 'AMPL有对应实例数据',
                  '有MiniZinc源码', '有问题描述', '二元变量数', '一般整数变量数', '连续变量数', '约束数']
        with index.open('w', newline='', encoding='utf-8') as stream:
            writer = csv.writer(stream)
            writer.writerow(fields)
            for name in ('choice', 'missing'):
                writer.writerow([name, 1, 0, 0, 0, 0, 0, 3, 0, 0, 1])
        self.app = Dashboard(self.repo)

    def test_models_zip_fallback_in_config_and_live_command(self):
        models = self.instances.parent / 'models'
        models.mkdir()
        archive = models.with_suffix('.zip')
        archive.touch()
        self.assertEqual(self.app.config()['models'], '../data/miplib2017/models.zip')
        args = dict(mode='live', names=['choice'], base_url='http://localhost:8000/v1', llm_model='stub')
        cmd, _, _ = self.app._command(args, self.app.runs / 'new')
        self.assertEqual(cmd[cmd.index('--models-zip') + 1], str(archive))
        (models / 'example.mod').touch()
        self.assertEqual(self.app.config()['models'], '../data/miplib2017/models')

    def test_catalog_and_scoped_paths(self):
        self.assertTrue(self.app.config()['exists']['index'])
        rows = self.app.catalog({})['rows']
        self.assertEqual([r['available'] for r in rows], [True, False])
        catalog_only = self.app.catalog({'instances': '../not-installed'})
        self.assertIn('warning', catalog_only)
        self.assertFalse(any(row['available'] for row in catalog_only['rows']))
        with self.assertRaises(ValueError):
            self.app.catalog({'instances': '../../outside'})
        with self.assertRaises(ValueError):
            self.app.detail('../outside')
        with self.assertRaises(ValueError):
            self.app.start(dict(mode='baseline', names=['missing']))

    def test_optional_toy_catalog_is_separate_from_miplib(self):
        folder = Path('example/mip_to_cp/toy')
        shutil.copytree(Path(__file__).resolve().parents[1] / folder, self.repo / folder)
        self.assertFalse(self.app.config()['toy'])
        demo = self.app.runs / 'Mac-demo-12'
        demo.mkdir()
        (demo / 'batch.json').write_text('{}')
        self.assertTrue(self.app.config()['toy'])
        params = dict(scope='toy', index='missing.csv', instances='missing',
                      models='missing.zip', solu='missing.solu')
        rows = self.app.catalog(params)['rows']
        self.assertEqual([r['instance'] for r in rows], [f'toy-{i:02d}' for i in range(1, 13)])
        self.assertTrue(all(r['available'] and not r['benchmark'] for r in rows))
        self.assertEqual({r['subtier'] for r in rows}, {'P3b', 'P3c', 'P4'})
        self.assertEqual([r['instance'] for r in self.app.catalog({})['rows']], ['choice', 'missing'])
        params.update(mode='live', names=['toy-09', 'toy-01'], llm_model='stub',
                      base_url='http://localhost:8000/v1')
        cmd, _, count = self.app._command(params, self.app.runs / 'new')
        args = interface().parse_args(cmd[cmd.index('mip_to_cp') + 1:])
        self.assertEqual((count, args.names), (2, params['names']))
        self.assertEqual(args.index, self.repo / folder / 'index.csv')
        self.assertEqual(args.instances, self.repo / folder)
        self.assertFalse(args.models_zip or args.models_dir or args.solu)

    def test_compact_batch_keeps_outcomes_and_full_export_separate(self):
        root = self.app.runs / 'many'
        root.mkdir()
        row = dict(instance='choice', status='COMPLETED', tier='P2', subtier='P2a',
                   primary_comparison={'outcome':'C_faster', 'A_over_C_wall_time':2},
                   protocol={'version':4}, candidate_generation_seconds=3,
                   C=dict(status='OPTIMAL', verification='PASS', seconds=1, kind='optimality_only',
                          original_objective='5/2', performance={'checkpoints':[{'seconds':60}]}))
        data = dict(cases=[row, {'instance':'missing', 'status':'MISSING_INPUT'}],
                    outcomes={'MISSING_INPUT':1}, performance={'checkpoints':[]})
        (root / 'batch.json').write_text(json.dumps(data))
        report = self.app.detail('many', compact=True)['report']
        self.assertTrue(report['compact'])
        item, missing = report['cases']
        self.assertEqual(missing, data['cases'][1])
        self.assertEqual(report['performance'], data['performance'])
        self.assertEqual(item['primary_comparison'], row['primary_comparison'])
        self.assertEqual(item['C']['kind'], 'optimality_only')
        self.assertEqual(item['C']['original_objective'], '5/2')
        self.assertNotIn('protocol', item)
        self.assertNotIn('performance', item['C'])
        self.assertEqual(self.app.detail('many')['report'], data)

    def test_native_web_options_and_public_summary(self):
        params = dict(mode='live', names=['choice'], wire_api='responses', linear_backend='ortools',
                      reasoning_summary=True, reasoning_effort='medium', llm_model='stub',
                      base_url='http://localhost:8000/v1')
        with patch('mip_to_cp.web.find_spec', return_value=object()):
            cmd, _, _ = self.app._command(params, self.app.runs / 'new')
            args = interface().parse_args(cmd[cmd.index('mip_to_cp') + 1:])
            self.assertEqual(args.linear_backend, 'ortools')
            self.assertTrue(args.reasoning_summary)
            self.assertEqual(args.reasoning_effort, 'medium')
            for change in (dict(wire_api='chat'), dict(matrix_context='fzn'), dict(skip_linear=True)):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.app._command({**params, **change}, self.app.runs / 'new')
        with patch('mip_to_cp.web.find_spec', return_value=None):
            with self.assertRaisesRegex(ValueError, 'ortools'):
                self.app._command(params, self.app.runs / 'new')

    def test_analysis_and_lazy_diagnostics_are_read_only(self):
        root = self.app.runs / 'review'
        directory = root / 'choice'
        trial = directory / 'C-structured/run-002'
        trial.mkdir(parents=True)
        log = [json.dumps({'type':'comment', 'comment':text}) for text in
               ('CpSolverResponse summary:', 'branches: 12', 'conflicts: 3')]
        (trial / 'solver.jsonl').write_text('\n'.join(log))
        timing = dict(limit_seconds=60, checkpoints=[
            dict(seconds=60, proof_status='OPTIMAL', incumbent_status='verified')])
        group = dict(status='OPTIMAL', verification='PASS', original_objective='5/2', performance=timing)
        a = dict(group, seconds=4, solver_stats=dict(mip_node_count=7, token=4))
        c = dict(group, seconds=2, kind='optimality_only')
        case = dict(instance='choice', groups={'A':a, 'C':dict(c, attempt=2, directory='/ignore')})
        (directory / 'report.json').write_text(json.dumps(case))
        row = dict(instance='choice', tier='P1', subtier='P1b', A=a, C=c,
                   candidate_generation_seconds=2, primary_comparison=dict(candidate_route_seconds=5))
        batch = json.dumps(dict(cases=[row, dict(instance='missing', tier='P4', status='MISSING_INPUT')]))
        (root / 'batch.json').write_text(batch)
        server = make_server(0, self.repo)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval':.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)

        def fetch(path):
            base = f'http://127.0.0.1:{server.server_port}/api/runs/review/'
            with urlopen(base + path, timeout=4) as response:
                return json.load(response)

        with patch('mip_to_cp.web.solver_stats', side_effect=AssertionError('logs read eagerly')):
            result = fetch('analysis')
            self.assertEqual(result['total'], 2)
            self.assertAlmostEqual(result['paired_ratio'], 2)
            self.assertAlmostEqual(fetch('analysis?pair=AC&clock=route&shift=10')['paired_ratio'], .8)
        stats = fetch('stats?pair=AC&tier=P1b&kind=optimality_only')
        self.assertEqual(len(stats['rows']), 1)
        groups = stats['rows'][0]['groups']
        self.assertEqual(groups['A'], dict(mip_node_count=7, seconds=4))
        self.assertEqual(groups['C']['branches'], 12)
        self.assertEqual(groups['C']['candidate_route_seconds'], 5)
        self.assertEqual(fetch('cases/choice/stats')['rows'][0]['groups']['C']['conflicts'], 3)
        for path in ('analysis?pair=AB', 'analysis?shift=0', 'stats?unknown=1'):
            with self.assertRaises(HTTPError) as exc:
                fetch(path)
            self.assertEqual(exc.exception.code, 400)
        self.assertEqual((root / 'batch.json').read_text(), batch)

    def test_diagnostics_reject_case_symlinks(self):
        root = self.app.runs / 'external'
        root.mkdir()
        (root / 'link').symlink_to(self.work, target_is_directory=True)
        (root / 'batch.json').write_text(json.dumps({'cases':[dict(instance='link', A={}, C={})]}))
        with self.assertRaises(ValueError):
            self.app.analysis('external', {}, diagnostics=True)

    def test_server_never_returns_key_or_reuses_it_on_another_endpoint(self):
        params = dict(mode='live', names=['choice'], cp_search='default', seconds=20, seed=5,
                      checkpoints=[2, 10], skip_linear=True, matrix_context='mps')
        with patch.dict(os.environ, {'LLM_BASE_URL': 'http://localhost:8000/v1',
                                     'LLM_API_KEY': 'test-secret', 'LLM_MODEL': 'test-model'}):
            self.assertNotIn('test-secret', json.dumps(self.app.config()))
            cmd, env, _ = self.app._command(params, self.app.runs / 'new')
            self.assertNotIn('test-secret', ' '.join(cmd))
            args = interface().parse_args(cmd[cmd.index('mip_to_cp') + 1:])
            self.assertTrue(args.live and args.skip_linear)
            self.assertEqual((args.names, args.matrix_context, args.checkpoints), (['choice'], 'mps', [2, 10]))
            self.assertEqual(env['LLM_API_KEY'], 'test-secret')
            params['base_url'] = 'http://localhost:8200/v1'
            _, env, _ = self.app._command(params, self.app.runs / 'new')
            self.assertFalse(env.get('LLM_API_KEY') or env.get('OPENAI_API_KEY'))
            params['matrix_context'] = 'both'
            with self.assertRaises(ValueError):
                self.app._command(params, self.app.runs / 'new')

    def test_history_and_single_or_batch_replay(self):
        root = self.app.runs / 'old'
        root.mkdir()
        report = dict(instance='choice', groups={'C': {}}, status='COMPLETED')
        (root / 'report.json').write_text(json.dumps(report))
        params = dict(mode='replay', names=['choice'], replay_from='old')
        cmd, _, _ = self.app._command(params, self.app.runs / 'new')
        self.assertIn('run', cmd)
        self.assertEqual(self.app.case('old', 'choice'), report)
        (root / 'choice').mkdir()
        (root / 'report.json').rename(root / 'choice' / 'report.json')
        (root / 'batch.json').write_text(json.dumps({'cases': [report]}))
        cmd, _, _ = self.app._command(params, self.app.runs / 'new')
        self.assertIn('batch', cmd)
        self.assertEqual(self.app.history()['runs'][0]['completed'], 1)
        self.assertEqual(self.app.case('old', 'choice'), report)

    def test_same_origin_http_and_background_cli(self):
        server = make_server(0, self.repo)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        for header in ({'Origin': 'https://example.org'}, {'Host': 'example.org'}):
            with self.assertRaises(HTTPError) as denied:
                urlopen(Request(base + '/api/config', headers=header), timeout=5)
            with denied.exception as response:
                self.assertEqual(response.code, 403)
        with urlopen(base + '/api/catalog', timeout=5) as response:
            self.assertEqual(len(json.load(response)['rows']), 2)
        with self.assertRaises(HTTPError) as invalid:
            urlopen(base + '/api/runs', data=b'{}', timeout=5)
        with invalid.exception as response:
            self.assertEqual(response.code, 400)
        command = [sys.executable, '-c', 'print("test-key")']
        with patch.object(server.app, '_command', return_value=(command, {**os.environ, 'LLM_API_KEY': 'test-key'}, 1)):
            request = Request(base + '/api/runs', data=b'{}', headers={'Content-Type': 'application/json'})
            with urlopen(request, timeout=5) as response:
                run_id = json.load(response)['id']
            server.app.watcher.join(5)
        with urlopen(base + '/api/runs/' + run_id, timeout=5) as response:
            detail = json.load(response)
            self.assertEqual(detail['status'], 'completed')
            self.assertEqual(detail['log'].strip(), '***')

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux process-tree cleanup')
    def test_stop_closes_independent_solver_session(self):
        # The simulated solver inherits the output pipe, just like a nested CLI
        # process. The reader can only finish after the entire tree has exited.
        script = ('import subprocess, sys, time; '
                  'subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"], '
                  'start_new_session=True); print("ready", flush=True); time.sleep(15)')
        with patch.object(self.app, '_command', return_value=([sys.executable, '-c', script], os.environ, 1)):
            run_id = self.app.start({})['id']
            try:
                with self.assertRaises(ValueError):
                    self.app.start({})
                deadline = time.monotonic() + 4
                while not self.app.detail(run_id)['log'] and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertIn('ready', self.app.detail(run_id)['log'])
            finally:
                self.app.stop(run_id)
        self.assertFalse(self.app.watcher.is_alive())
        self.assertEqual(self.app.history()['runs'][0]['status'], 'stopped')
