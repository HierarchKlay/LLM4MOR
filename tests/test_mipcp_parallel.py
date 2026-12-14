"""Concurrent cases use actual child processes and a local driver fixture only."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from mip_to_cp.__main__ import execute, interface, write_batch
from mip_to_cp.parallel import _stop_tree

ROOT = Path(__file__).resolve().parents[1]
TOY = ROOT / 'example' / 'mip_to_cp' / 'toy'


class BatchOptionsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / 'out'
        self.args = ['batch', str(TOY / 'index.csv'), str(TOY), '--output', str(self.output),
                     '--scope', 'collection', '--names', 'toy-03', 'toy-12', 'toy-02', '--no-native']

    def test_options_checked_before_starting(self):
        parser = interface()
        defaults = parser.parse_args(self.args)
        self.assertEqual((defaults.jobs, defaults.workers, defaults.llm_retries), (1, 1, 3))
        for flags in (['--jobs', '0'], ['--jobs', '33'], ['--llm-retries', '-1'],
                      ['--llm-retries', '11'], ['--reuse-from', str(self.root)],
                      ['--reuse-from', str(self.output)]):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                execute(parser.parse_args(self.args + flags))
        self.assertFalse(self.output.exists())

    def test_reuse_counts_and_interrupted_source(self):
        previous = self.root / 'prior'
        previous.mkdir()
        (previous / 'baselines.json').write_text('{}')
        opts = interface().parse_args(self.args + ['--reuse-from', str(previous)])
        with patch('mip_to_cp.__main__._cases', return_value=iter_results()):
            self.assertEqual(execute(opts), 0)
        batch = json.loads((self.output / 'batch.json').read_text())
        self.assertEqual(batch['reuse_from'], 'prior')
        self.assertEqual(batch['reused_counts'], {'A': 2, 'B': 1})
        self.assertEqual(batch['cases'][0]['A']['reused_from'], {'run_id': 'prior'})
        self.assertEqual(batch['planned'], 3)
        self.assertEqual(batch['selected_instances'], ['toy-03', 'toy-12', 'toy-02'])

    def driver(self, code):
        driver = self.root / 'minizinc'
        driver.write_text("""#!/usr/bin/env python3
import json, os, time, sys
from pathlib import Path

if '--version' in sys.argv:
    print('test driver')
    sys.exit()
if '--solvers-json' in sys.argv:
    print('[{"id":"cp-sat","name":"OR Tools CP-SAT"}]')
    sys.exit()

root = Path.cwd().parent.parent
name = Path.cwd().parent.name
pending = root / (name + '.pending')
pending.write_text(str(os.getpid()))
pending.replace(root / (name + '.ready'))
""" + code, encoding='utf-8')
        driver.chmod(0o755)
        return ['--minizinc', str(driver), '--seconds', '12', '--workers', '3', '--jobs', '2']

    @unittest.skipUnless(os.name == 'posix', 'requires executable test fixture')
    def test_real_concurrency_progress_order_and_solver_failure(self):
        # The first two drivers wait for one another. A serial run cannot pass.
        # The third may only start once the second has been archived.
        flags = self.driver("""
assert sys.argv[sys.argv.index('-p') + 1] == '3'
deadline = time.monotonic() + 8
while True:
    assert time.monotonic() < deadline
    batch = json.loads((root / 'batch.json').read_text())
    if name == 'toy-12' and (root / 'toy-03.ready').is_file():
        assert not batch['cases']
        break
    if name == 'toy-03' and batch['cases']:
        assert batch['cases'][0]['instance'] == 'toy-12'
        break
    if name == 'toy-02':
        assert batch['cases'][0]['instance'] == 'toy-12'
        print('deliberate solver failure', file=sys.stderr)
        sys.exit(2)
    time.sleep(.02)
print('{"type":"status","status":"UNKNOWN","time":100}')
""")
        with patch('mip_to_cp.__main__.write_batch', wraps=write_batch) as save:
            self.assertEqual(execute(interface().parse_args(self.args + flags)), 1)
        self.assertEqual(save.call_count, 4)
        self.assertEqual(save.call_args_list[0].args[1], [])
        self.assertEqual(save.call_args_list[1].args[1][0]['instance'], 'toy-12')
        batch = json.loads((self.output / 'batch.json').read_text())
        self.assertEqual((batch['jobs'], batch['effective_jobs'], batch['workers']), (2, 2, 3))
        self.assertEqual([row['instance'] for row in batch['cases']], ['toy-03', 'toy-12', 'toy-02'])
        self.assertEqual(batch['outcomes'], {'COMPLETED': 2, 'ERROR': 1})
        self.assertEqual(batch['cases'][-1]['B']['status'], 'ERROR')
        for row in batch['cases']:
            self.assertTrue((self.output / row['instance'] / 'report.json').is_file())

    @unittest.skipUnless(sys.platform.startswith('linux'), 'checks Linux /proc for live solver processes')
    def test_cli_interrupt_reaps_workers_and_independent_drivers(self):
        flags = self.driver('time.sleep(30)\n')
        cli = subprocess.Popen([sys.executable, '-B', '-u', '-m', 'mip_to_cp', *self.args, *flags],
                               cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while len(list(self.output.glob('*.ready'))) < 2 and time.monotonic() < deadline:
                time.sleep(.02)
            pids = [int(p.read_text()) for p in self.output.glob('*.ready')]
            self.assertEqual(len(pids), 2)
            cli.send_signal(signal.SIGINT)
            log, _ = cli.communicate(timeout=5)
            self.assertEqual(cli.returncode, 130, log)
            batch = json.loads((self.output / 'batch.json').read_text())
            self.assertEqual((batch['cases'], batch['planned']), ([], 3))
            for pid in pids:
                try:
                    state = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].strip()[0]
                except FileNotFoundError:
                    continue
                self.assertIn(state, ('Z', 'X'))
        finally:
            _stop_tree(cli)
            cli.communicate(timeout=5)


def iter_results():
    reused = {'reused_from': {'run_id': 'prior'}}
    yield 1, dict(instance='toy-12', status='COMPLETED', A=reused)
    yield 0, dict(instance='toy-03', status='COMPLETED', A=reused, B=reused)


if __name__ == '__main__':
    unittest.main()
