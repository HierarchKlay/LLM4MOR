"""Archive import regression tests, using synthetic MPS and report metadata only."""
from copy import deepcopy
import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from additions import validate
import history_links as hist
from paired import analyze
from test_paired import extra, live, result


def old_report(case, old='original-name'):
    a=dict(result('OPTIMAL','12'), backend='HiGHS',version='1.16.1')
    c=dict(result('OPTIMAL','12'),solver_id='cp-sat',solver_version='9.15',backend_num_workers=1,
           official_checker={'accepted':True,'message':'sensitive'},kind='feasible_set')
    return dict(instance=old,source_sha256=case['source_sha256'],dzn_sha256=case['dzn_sha256'],
                matrix=case['matrix'],protocol=dict(seconds=300,clock='engine_input_wall',jobs=3,workers=1,
                seed=0,relative_gap_limit=0,absolute_gap_limit=0,matrix_context='summary',cp_search='free'),
                workers=1,limit_seconds=300,groups=dict(A=a,C=c),input_mode='blind',
                llm_model='model-v1',candidate_source='live_llm',evidence=[])


def find(case,report,**kwargs):
    return hist.candidates(case,report,'old-batch',hist.digest_of(report),**kwargs)[0]


def decorated(case,links):
    return dict(case,history={g:v['meta'] for g,v in links.items()}, **{g:v['run'] for g,v in links.items()})


class HistoricalResults(unittest.TestCase):
    def setUp(self):
        self.tmp=Path(self.enterContext(TemporaryDirectory()))
        self.case=extra()
        self.legacy=old_report(self.case)

    def test_gzip_rename_matches_original_bytes_and_dzn(self):
        data=Path(__file__).with_name('demo.mps').read_bytes()
        src=self.tmp/'original-name.mps.gz'
        src.write_bytes(gzip.compress(data,mtime=0))
        before=validate(src)
        old=old_report(before)
        # A filename change is distinct from modifying or repacking the source.
        target=src.rename(self.tmp/'renamed.mps.gz')
        case=dict(validate(target),instance='renamed',extra=True)
        opt=find(case,old)[0]
        self.assertEqual(hist.describe(opt)['arms'],'AC')
        self.assertEqual(hist.describe(opt)['original'],'original-name')
        self.assertNotIn('sensitive',json.dumps(opt))
        for key in ('source_sha256','dzn_sha256'):
            self.assertFalse(find(case,dict(old,instance='renamed',**{key:'0'*64})))
        target.write_bytes(gzip.compress(data,mtime=555))
        self.assertNotEqual(sha256(target.read_bytes()).hexdigest(),case['source_sha256'])
        self.assertFalse(find(validate(target),old))

    def test_mismatch_or_bad_cp_still_leaves_native_reference(self):
        for key,value in [('seconds',600),('seed',123),('workers',3),('baseline_feedback',True),
                          ('relative_gap_limit',.01),('clock','solve_only')]:
            old=deepcopy(self.legacy)
            old['protocol'][key]=value
            opt=find(self.case,old)[0]
            self.assertEqual(hist.describe(opt)['arms'],'A')
            self.assertTrue(opt['notice'])
        for bad in [dict(solver_version='9.14'),dict(official_checker={'accepted':False}),
                    dict(inherited_from='A'),dict(verification='FAIL'),dict(contradiction='infeasible'),
                    dict(model_changed=True,original_objective='1'),dict(watchdog=True)]:
            old=deepcopy(self.legacy)
            old['groups']['C'].update(bad)
            self.assertEqual(hist.describe(find(self.case,old)[0])['arms'],'A')
        old=dict(self.legacy,candidate_source='routed_highs')
        del old['dzn_sha256']
        self.assertEqual(hist.describe(find(self.case,old)[0])['arms'],'A')
        self.assertEqual(hist.describe(find(self.case,dict(self.legacy,input_mode='reference_allowed'))[0])['arms'],'A')

    def test_only_available_checkpoints_and_known_model_compatibility(self):
        self.legacy['groups']['C']['performance']['checkpoints'].pop(0)
        opt=find(self.case,self.legacy)[0]
        self.assertIn('60 秒',opt['notice'])
        case=decorated(self.case,opt['records'])
        current=live('D',result('OPTIMAL','12'))
        current['llm_model']='model-v1'
        report=analyze([case],{('D','new'):current})
        self.assertEqual(report['60']['summary']['paired'],0)
        self.assertEqual(report['300']['summary']['paired'],1)
        current['llm_model']='model-v2'
        row=analyze([case],{('D','new'):current})['300']['rows']['new']
        self.assertEqual(row['code'],'failed')
        self.assertIn('模型标识',row['reason'])

    def test_native_conflict_and_renamed_cp_are_checked_in_original_units(self):
        self.legacy['groups']['A']=result('OPTIMAL','10')
        case=decorated(self.case,find(self.case,self.legacy)[0]['records'])
        for block in analyze([case],{('D','new'):live('D',result('OPTIMAL','12'))}).values():
            self.assertEqual(block['summary']['conflict'],1)
            self.assertIn('历史 A',block['rows']['new']['reason'])

    def test_stored_snapshot_is_bound_to_target_and_has_no_raw_prompts(self):
        link=find(self.case,self.legacy)[0]['records']
        path=self.tmp/'history.json'
        hist.store(path,self.case,link)
        self.assertEqual(hist.restore(path,self.case),link)
        self.assertNotIn('sensitive',path.read_text())
        with self.assertRaises(ValueError):
            hist.restore(path,dict(self.case,instance='other'))
        raw=json.loads(path.read_text())
        raw['links']['A']['run']['seconds']=77
        path.write_text(json.dumps(raw))
        with self.assertRaises(ValueError):
            hist.restore(path,self.case)

    def test_case_name_or_bare_batch_row_never_suffices(self):
        for original in ('../outside','', 'bad/dir'):
            self.assertFalse(find(self.case,dict(self.legacy,instance=original)))
        with self.assertRaises(ValueError):
            find(self.case,dict(cases=[dict(instance=self.case['instance'])]))
        self.assertFalse(find(self.case,dict(self.legacy,source_sha256=None)))
        with self.assertRaises(ValueError):
            hist.read_document(b'{"x":NaN}')

    def test_search_does_not_follow_links_and_skips_active_batch(self):
        runs=self.tmp/'runs'
        chosen=runs/'old'/'instance'/'report.json'
        chosen.parent.mkdir(parents=True)
        chosen.write_text('{}')
        (runs/'linked').symlink_to(chosen.parent,target_is_directory=True)
        (runs/'report.json').symlink_to(chosen)
        (runs/'old'/'instance'/'baselines.json').write_text('{}')
        current=self.tmp/'mip-rewrite-runs'/'active'
        current.mkdir(parents=True)
        (current/'mip-rewrite-summary.json').write_text('{}')
        self.assertEqual(list(hist.sources(self.tmp,[runs,chosen.parent],current)),[(chosen,'old')])

    def test_frozen_snapshot_model_digest_is_not_a_sampling_digest(self):
        row=dict(self.case,instance='old',extra=False,**self.legacy['groups'])
        doc=dict(format='llm4mor-cd-v2',model='D-model',protocol=self.legacy['protocol'],cases=[row])
        review={'old':dict(sha256='e'*64,files=2,main_sha256='d'*64)}
        opt=find(self.case,doc,packaged=True,review=review)[0]
        meta=opt['records']['C']['meta']
        self.assertEqual(meta['sampling'],{'files':2,'main_sha256':'d'*64})
        self.assertEqual(meta['model'],'')
        self.assertEqual(meta['source'],hist.PACKAGED)


if __name__=='__main__':
    unittest.main()
