"""Placement with synthetic sysfs and real spawned children, no solver dependency."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mip_to_cp import affinity, parallel


class PlacementTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.allowed = {0, 1, 2, 3, 4, 6}
        for target, name, value in (
                (affinity, '_CPU', self.root), (affinity, '_PMU', self.root / 'pmu'),
                (sys, 'platform', 'linux'),
                (os, 'sched_getaffinity', lambda pid: self.allowed),
                (os, 'sched_setaffinity', lambda pid, mask: None)):
            mock = patch.object(target, name, value, create=True)
            mock.start()
            self.addCleanup(mock.stop)

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + '\n', encoding='ascii')

    def siblings(self, groups):
        for cpu, text in groups.items():
            self.put(f'cpu{cpu}/topology/thread_siblings_list', text)

    def test_restricted_mask_deduplicates_siblings_and_honours_nonzero_ids(self):
        self.siblings({0: '0-1', 1: '0-1', 2: '2,7', 3: '3,8', 4: '4,6', 6: '4,6'})
        self.allowed.remove(0)
        self.assertEqual(affinity.cpu_slots(2, 2), [(1, 2), (3, 4)])
        with self.assertRaisesRegex(ValueError, 'at most 4'):
            affinity.cpu_slots(5, 1)

    def test_hybrid_without_smt_prefers_p_then_a_uniform_e_pool(self):
        self.siblings({cpu: str(cpu) for cpu in self.allowed})
        self.put('pmu/cpu_core/cpus', '4,6')
        self.put('pmu/cpu_atom/cpus', '0-3')
        self.assertEqual(affinity.cpu_slots(2, 1), [(4,), (6,)])
        self.assertEqual(affinity.cpu_slots(2, 2), [(0, 1), (2, 3)])
        with self.assertRaisesRegex(ValueError, 'one type'):
            affinity.cpu_slots(3, 2)

    def test_hybrid_smt_width_without_pmu(self):
        self.siblings({0: '0', 1: '1', 2: '2', 3: '3', 4: '4,5', 6: '6,7'})
        self.assertEqual(affinity.cpu_slots(1, 2), [(4, 6)])

    def test_no_silent_fallback(self):
        with self.assertRaisesRegex(ValueError, 'topology'):
            affinity.cpu_slots(1, 1)
        self.siblings({0: '0-1', 1: '1'})
        with self.assertRaisesRegex(ValueError, 'Inconsistent'):
            affinity.cpu_slots(1, 1)
        with patch.object(sys, 'platform', 'darwin'), self.assertRaisesRegex(ValueError, 'Linux'):
            affinity.cpu_slots(1, 1)
        for args in ((0, 1), (1, 0), (1, 1.5)):
            with self.assertRaises(ValueError):
                affinity.cpu_slots(*args)

    def test_bind_checks_actual_mask_and_restores_on_partial_success(self):
        with patch.object(os, 'sched_getaffinity', side_effect=[self.allowed, {1}]), \
             patch.object(os, 'sched_setaffinity') as pin:
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                affinity.bind((1, 2))
            self.assertEqual([args[0][1] for args in pin.call_args_list], [{1, 2}, self.allowed])
        for cpus in ((), (2, 2), (5,)):
            with self.assertRaises(ValueError):
                affinity.bind(cpus)
        with patch.object(os, 'sched_setaffinity', side_effect=PermissionError('denied')), \
             self.assertRaisesRegex(ValueError, 'denied'):
            affinity.bind((2,))

    def test_empty_or_overlapping_slots_are_rejected(self):
        for slots in ([], [()], [(0, 1), (1, 2)]):
            with self.assertRaises(ValueError):
                list(parallel.parallel_cases([], 2, slots))


def _probe_worker(sender, task, cpus):
    # Run inside the actual spawned process. Substitute only the body of one case.
    def probe(row, root, options):
        actual = sorted(os.sched_getaffinity(0))
        child = subprocess.check_output(
            [sys.executable, '-c', 'import os; print(sorted(os.sched_getaffinity(0)))'], text=True)
        name = row['instance']
        if name == 'first':
            deadline = time.monotonic() + 10
            while not (root / 'third').exists():
                if time.monotonic() > deadline:
                    raise TimeoutError('The second slot was not released')
                time.sleep(.02)
        else:
            (root / name).touch()
        return options.assigned_cpus, actual, child.strip()

    with patch('mip_to_cp.__main__._batch_case', probe):
        parallel._worker(sender, task, cpus)


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux affinity')
class WorkerTests(unittest.TestCase):
    def test_only_free_slot_is_recycled_and_no_parent_affinity_change(self):
        original = os.sched_getaffinity(0)
        if len(original) < 2:
            self.skipTest('Requires two allowed CPUs')
        a, b = sorted(original)[:2]
        with tempfile.TemporaryDirectory() as folder, patch.object(parallel, '_worker', _probe_worker):
            tasks = [(dict(instance=name, tier='P1', subtier='P1a'), Path(folder), SimpleNamespace())
                     for name in ('first', 'second', 'third')]
            cases = dict(parallel.parallel_cases(tasks, 3, slots=[(a,), (b,)]))
        self.assertEqual(os.sched_getaffinity(0), original)
        for i, cpu in enumerate((a, b, b)):
            self.assertEqual(cases[i], ([cpu], [cpu], str([cpu])))

    def test_binding_error_is_a_case_error(self):
        task = (dict(instance='demo', tier='P1', subtier='P1a'), None, SimpleNamespace())
        results = list(parallel.parallel_cases([task], 2, slots=[(-1,)]))
        self.assertEqual(results[0][1]['status'], 'ERROR')
        self.assertIn('CPU affinity failed', results[0][1]['diagnostic'])


if __name__ == '__main__':
    unittest.main()
