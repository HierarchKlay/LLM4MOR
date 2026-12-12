from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from mip_to_cp.lessons import archive_lessons, build_lessons


class LessonsTests(unittest.TestCase):
    def setUp(self):
        first = dict(status='OPTIMAL', verification='FAIL', kind='optimality_only',
                     verification_error='original row ASSIGN violated: activity 2',
                     model_sha256='a' * 64, mapping='bool2int(choice != j)', repair_requested=True)
        last = dict(status='OPTIMAL', verification='PASS', kind='optimality_only',
                    model_sha256='b' * 64, mapping='bool2int(choice = j)',
                    original_objective='5/2', seconds=2, audit={'status': 'PASS'},
                    justification='Encode an exactly-one row with a choice variable.')
        native = dict(status='OPTIMAL', verification='PASS', original_objective='5/2', seconds=4)
        self.report = dict(instance='choice', status='COMPLETED', candidate_source='live_llm',
                           groups={'A': native, 'C': last}, attempts=[first, last],
                           primary_comparison={'outcome': 'C_faster', 'A_over_C_wall_time': 2,
                                               'A_over_C_route_time': 0.8, 'candidate_route_seconds': 5})

    def test_pure_derivation_tracks_verified_repair_and_costs(self):
        before = deepcopy(self.report)
        with patch.object(Path, 'open', side_effect=AssertionError('no filesystem reads')), \
             patch('urllib.request.urlopen', side_effect=AssertionError('no network')):
            card = build_lessons(self.report)
            self.assertEqual(card, build_lessons(before))
        self.assertEqual(self.report, before)
        self.assertEqual(card['review_status'], 'pending')
        self.assertTrue({'repaired', 'channel', 'projection_row', 'choice'} <= set(card['tags']))
        self.assertIn('ASSIGN', card['attempts'][0]['diagnostic'])
        self.assertIn('映射说明有变化', card['attempts'][1]['change'])
        self.assertIn('FAIL 变为 PASS', card['attempts'][1]['change'])
        self.assertIn('不能证明', card['summary'])
        self.assertIn('overhead', card['tags'])
        self.assertIn('用时优势消失', card['summary'])
        self.assertEqual(card['comparison']['A_over_C_route_time'], 0.8)
        self.assertEqual(card['comparison']['A_over_C_wall_time'], 2)

    def test_single_case_outputs_and_regeneration_do_not_import_other_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'report.json').write_text('unchanged')
            card = archive_lessons(self.report, root)
            path = root / 'lessons'
            self.assertEqual(set(p.name for p in path.iterdir()), {'README.md', 'lessons.json'})
            data = (path / 'lessons.json').read_text(encoding='utf-8')
            notes = (path / 'README.md').read_text(encoding='utf-8')
            self.assertEqual(json.loads(data), card)
            self.assertIn('"artifact_type": "mipcp_postrun_lessons"', data[:80])
            self.assertIn('<!-- mipcp_postrun_lessons -->', notes.splitlines()[:3])
            self.assertIn('待人工复核', notes)
            self.assertIn('第 2 轮', notes)
            (path / 'lessons.json').write_text('not valid json')
            (path / 'README.md').write_text('canary')
            self.assertEqual(archive_lessons(self.report, root), card)
            self.assertEqual((path / 'README.md').read_text(encoding='utf-8'), notes)
            self.assertEqual((root / 'report.json').read_text(), 'unchanged')

    def test_no_model_requests_secrets_or_unescaped_markdown(self):
        private = 'forbidden-content'
        self.report.update(source=private, evidence=[private], protocol={'key': private})
        self.report['attempts'][0].update(status='ERROR', failure_reason='LLM API HTTP 429: ' + private)
        self.report['groups']['C'].update(model=private, request=private, mapping='sk-proj-' + private,
                                         justification='Authorization: Bearer ' + private)
        self.report['instance'] = 'x`\n<img src=hidden>'
        with tempfile.TemporaryDirectory() as tmp:
            card = archive_lessons(self.report, tmp)
            self.assertIn('request', card['tags'])
            for path in (Path(tmp) / 'lessons').iterdir():
                self.assertNotIn(private, path.read_text(encoding='utf-8'))
            self.assertNotIn('<img', (Path(tmp) / 'lessons/README.md').read_text(encoding='utf-8'))

    def test_passing_projection_does_not_cancel_other_failures(self):
        for key, value, tag in [('contradiction', 'Conflicting objective', 'conflict'),
                                ('reference_comparison', {'status': 'CONTRADICTION'}, 'reference_conflict'),
                                ('audit', {'status': 'FAIL'}, 'audit')]:
            report = deepcopy(self.report)
            report['groups']['C'][key] = value
            card = build_lessons(report)
            self.assertIn(tag, card['tags'])
            self.assertNotIn('repaired', card['tags'])
            self.assertEqual(card['comparison']['outcome'], 'excluded')
            self.assertIsNone(card['comparison']['A_over_C_wall_time'])

    def test_censored_result_and_empty_or_older_reports(self):
        self.report['candidate_source'] = 'frozen_run'
        self.report['groups']['C'].update(justification='Count fixed-total rows.', mapping='identity on x')
        self.report['primary_comparison']['outcome'] = 'C_only_optimal'
        self.report.pop('attempts')
        card = build_lessons(self.report)
        self.assertEqual(len(card['attempts']), 1)
        self.assertTrue({'identity', 'cardinality'} <= set(card['tags']))
        self.assertIn('仅 C', card['summary'])
        self.assertIn('复用', card['summary'])
        self.assertIsNone(card['comparison']['A_over_C_route_time'])
        self.report['groups'].pop('C')
        self.report.pop('primary_comparison')
        self.assertFalse(build_lessons(self.report)['attempts'])
        self.assertFalse(build_lessons({'status': 'UNSUPPORTED'})['tags'])

    def test_does_not_follow_archive_directory_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            external = root / 'other'
            external.mkdir()
            try:
                (root / 'lessons').symlink_to(external, target_is_directory=True)
            except OSError:
                self.skipTest('No permission to create directory links')
            with self.assertRaises(OSError):
                archive_lessons(self.report, root)
            self.assertFalse(list(external.iterdir()))


if __name__ == '__main__':
    unittest.main()
