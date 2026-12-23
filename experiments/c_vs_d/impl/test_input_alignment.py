"""Synthetic checks for fixed-cohort sampling, without solvers or an API."""
from hashlib import sha256
import threading
import unittest
from unittest.mock import patch

import service
from test_paired import case, record, result


class InputAlignment(unittest.TestCase):
    def setUp(self):
        self.name = 'fixture'
        self.raw = dict(main_sha256='a'*64, summary_sha256='b'*64, files=3)
        self.review = dict(self.raw, model='solve satisfy;', sha256=sha256(b'solve satisfy;').hexdigest())
        self.live = dict(self.raw, first_task_sha256='c'*64, sha256=sha256(b'attachments').hexdigest())
        c = case(result('OPTIMAL', '0'), self.name)
        self.enterContext(patch.object(service, 'BY_NAME', {self.name: c}))
        self.enterContext(patch.object(service, 'CASES', [c]))
        d = service.Desk.__new__(service.Desk)
        d.cases = {self.name: c}
        d.sources = {self.name: True}
        d.review = {self.name: self.review}
        d.lock = threading.RLock()
        d.links = {}
        d.results = {('D', self.name): dict(record(result(objective='2',bound='0')),sampling=self.live)}
        self.desk = d

    def test_legacy_model_digest_never_compared_with_attachment_digest(self):
        self.assertEqual(self.desk.reference_input(self.name), self.raw)
        self.assertNotEqual(self.live['sha256'], self.review['sha256'])
        self.assertEqual(service.match_input(self.live, self.desk.reference_input(self.name)),
                         dict(main_sha256=True, summary_sha256=True, files=True))
        for block in self.desk.pairs().values():
            self.assertEqual(block['aligned']['paired'],1)
            self.assertEqual(block['summary']['C_only'],1)
            self.assertEqual(block['rows'][self.name]['D']['incumbent_status'],'verified')

    def test_real_difference_affects_only_aligned_subset_in_fixed_cohort(self):
        for key, value in [('files',0),('main_sha256','d'*64),('summary_sha256','e'*64)]:
            with self.subTest(field=key), patch.dict(self.live,{key:value}):
                checks=service.match_input(self.live,self.desk.reference_input(self.name))
                self.assertEqual([k for k,v in checks.items() if not v],[key])
                for block in self.desk.pairs().values():
                    self.assertEqual(block['aligned']['paired'],0)
                    self.assertEqual(block['summary']['C_only'],1)

    def test_fresh_c_keeps_attachment_and_user_message_checks(self):
        self.desk.results['C','local']={'sampling':dict(self.live,sha256='d'*64)}
        checks=service.match_input(self.live,self.desk.reference_input('local'))
        self.assertTrue(checks['first_task_sha256'])
        self.assertFalse(checks['sha256'])
