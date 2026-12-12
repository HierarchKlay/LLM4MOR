import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mip_to_cp.__main__ import execute, interface, write_batch
from mip_to_cp.experiment import compare


EXAMPLE = Path(__file__).resolve().parents[1] / 'example' / 'mip_to_cp'
MINIZINC = os.environ.get('MIPCP_MINIZINC') or shutil.which('minizinc')


class WorkflowTests(unittest.TestCase):
    def test_proofs_and_bounds_against_original_verified_incumbents(self):
        feasible = dict(status='FEASIBLE', verification='PASS', original_objective='5/2')
        optimum = dict(feasible, status='OPTIMAL', original_objective='4')
        unknown = dict(status='UNKNOWN', verification='NO_SOLUTION', original_bound='3')
        self.assertTrue(compare(optimum, {'A': feasible}, 'min'))
        self.assertTrue(compare(unknown, {'B': feasible}, 'min'))
        self.assertIsNone(compare(unknown, {'B': feasible}, 'max'))
        self.assertTrue(compare(dict(unknown, status='INFEASIBLE'), {'A': feasible}, 'min'))

    def test_claims_counted_separately(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            rows = [
                dict(status='COMPLETED', C=dict(kind='feasible_set', verification='PASS'), B_over_C_wall_time=1.5),
                dict(status='VALIDATION_FAILED', C=dict(kind='optimality_only', verification='PASS')),
            ]
            write_batch(path, rows, 'benchmark')
            grouped = json.loads((path / 'batch.json').read_text())['by_claim']
            self.assertEqual(grouped['feasible_set']['matched_optimal_pairs'], 1)
            self.assertEqual(grouped['optimality_only']['validation_failed'], 1)

    @unittest.skipUnless(MINIZINC, 'Set MIPCP_MINIZINC to a MiniZinc installation with OR-Tools CP-SAT')
    def test_toy_batch_uses_one_fixed_model_and_no_llm(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'batch'
            toy = EXAMPLE / 'toy'
            args = interface().parse_args([
                'batch', str(toy / 'index.csv'), str(toy), '--scope', 'collection',
                '--names', 'toy-01', 'toy-12', '--candidate', str(EXAMPLE / 'feasible_set.json'),
                '--audit-limit', '8', '--no-native', '--minizinc', MINIZINC, '--output', str(out)])
            self.assertEqual(execute(args), 0)
            batch = json.loads((out / 'batch.json').read_text())
            self.assertEqual(batch['scope'], 'toy')
            self.assertEqual(batch['outcomes'], {'COMPLETED': 2})
            for row in batch['cases']:
                self.assertEqual(row['candidate_source'], 'supplied_candidate')
                self.assertEqual(row['C']['verification'], 'PASS')
                self.assertEqual(row['C']['original_objective'], row['B']['original_objective'])
                report = json.loads((out / row['instance'] / 'report.json').read_text())
                self.assertEqual(report['groups']['C']['audit']['status'], 'PASS')

    @unittest.skipUnless(MINIZINC, 'Set MIPCP_MINIZINC to a MiniZinc installation with OR-Tools CP-SAT')
    def test_live_http_query_repair_verification_and_withholding(self):
        good = (EXAMPLE / 'optimality_only.json').read_text()
        bad = json.loads(good)
        bad['model'] = bad['model'].replace('constraint choice != 2;', 'constraint choice = 3;')
        requests = []
        replies = iter([json.dumps({'query': {'kind': 'rows', 'start': 1, 'count': 1}}), json.dumps(bad), good])

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                reply = {'choices': [{'message': {'content': next(replies)}}]}
                body = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp) / 'run'
                references = Path(tmp) / 'known.solu'
                references.write_text('=best= choice 91234567\n')
                args = interface().parse_args(['run', str(EXAMPLE / 'choice.mps'), '--output', str(directory),
                    '--minizinc', MINIZINC, '--live', '--llm-model', 'test-stub', '--no-native',
                    '--base-url', f'http://127.0.0.1:{server.server_port}/v1', '--solu', str(references),
                    '--repairs', '1', '--audit-limit', '8', '--seconds', '20'])
                self.assertEqual(execute(args), 0)
                report = json.loads((directory / 'report.json').read_text())
                self.assertEqual(len(requests), 3)
                self.assertNotIn('91234567', json.dumps(requests))
                self.assertIn('contradiction', report['attempts'][0])
                first = report['attempts'][0]
                self.assertTrue(first['repair_requested'])
                self.assertEqual(first['failure_reason'], first['contradiction'])
                self.assertIn(first['failure_reason'], str(requests[-1]))
                for attempt in report['attempts']:
                    path = directory / attempt['directory'] / attempt['mapping_file']
                    mapping = json.loads(path.read_text())
                    self.assertEqual(mapping['model_sha256'], attempt['model_sha256'])
                    self.assertEqual(mapping['output'], 'x')
                    self.assertEqual(len(mapping['original_columns']), 3)
                candidate = report['groups']['C']
                self.assertEqual((candidate['kind'], candidate['original_objective']), ('optimality_only', '5/2'))
                self.assertEqual(candidate['verification'], 'PASS')
                self.assertEqual(candidate['audit']['pruned'], 1)
                self.assertEqual(candidate['audit']['status'], 'PASS')
                self.assertEqual(candidate['reference_comparison']['status'], 'IMPROVED_BEST_KNOWN')
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
