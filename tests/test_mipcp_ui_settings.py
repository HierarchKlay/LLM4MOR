"""Dashboard setting validation and compact result labels. No external services."""

from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from mip_to_cp.web import Dashboard


class DashboardSettingsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        example = Path('example/mip_to_cp')
        shutil.copytree(Path(__file__).resolve().parents[1] / example, root / example)
        self.web = Dashboard(root)

    def command(self, **overrides):
        params = dict(mode='baseline', scope='toy', names=['toy-01', 'toy-02'])
        params.update(overrides)
        return self.web._command(params, self.web.runs / 'new')[0]

    def test_defaults_and_ratio(self):
        self.assertFalse({'--relative-gap', '--detailed-logs', '--pin-cores'} & set(self.command()))
        command = self.command(relative_gap=0.01, detailed_logs=True)
        self.assertEqual(command[command.index('--relative-gap') + 1], '0.01')
        self.assertIn('--detailed-logs', command)
        for gap in (-1, 1, 100, True, float('inf'), float('nan'), '0.1', None):
            with self.subTest(gap=gap), self.assertRaises(ValueError):
                self.command(relative_gap=gap)
        for key in ('detailed_logs', 'pin_cores'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.command(**{key: 1})

    @patch('mip_to_cp.web._can_pin', return_value=True)
    @patch('mip_to_cp.affinity.cpu_slots')
    def test_pin_preflight_and_single_case(self, slots, can_pin):
        self.assertTrue(self.web.config()['can_pin_cores'])
        self.assertIn('--pin-cores', self.command(jobs=5, workers=2, pin_cores=True))
        slots.assert_called_once_with(2, 2)
        self.assertIn('--pin-cores', self.command(jobs=1, pin_cores=True))
        slots.assert_called_with(1, 1)
        with self.assertRaises(ValueError):
            self.command(scope='demo', names=['choice'], pin_cores=True)
        slots.side_effect = ValueError('insufficient cores')
        with self.assertRaisesRegex(ValueError, 'insufficient cores'):
            self.command(pin_cores=True)
        can_pin.return_value = False
        with self.assertRaisesRegex(ValueError, 'Linux'):
            self.command(pin_cores=True)

    def test_summary_identifies_tolerance_and_different_job_counts(self):
        public = dict(relative_gap_limit=.01, pin_cores=True, detailed_logs=True)
        row = dict(instance='test', protocol=dict(**public, environment={'processor': 'host data'}),
                   A=dict(status='FEASIBLE', gap_termination=True, reused_from=dict(different_jobs=True)))
        overview = self.web._batch_overview(dict(cases=[{'status': 'MISSING_INPUT'}, row]))
        for key, value in public.items():
            self.assertEqual(overview[key], value)
        self.assertNotIn('protocol', overview['cases'][1])
        self.assertEqual(overview['cases'][1]['A'], row['A'])
        self.assertEqual(self.web._batch_overview({'cases': []})['cases'], [])
