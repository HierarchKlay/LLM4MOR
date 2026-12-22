"""Regression tests for projection checks and post-hoc validation."""
from engine import *
from selfcheck import Example
from itertools import product
from unittest.mock import patch
import builtins, runpy, time
import tempfile,highspy,unittest,contextlib,io

class Incorrect:
    model='fixture-invalid'
    calls=0
    def chat(self,msg,temperature):
        self.calls+=1
        task=json.loads(msg[1]['content'])
        if set(task)&{'A','C','reference','history'}:
            raise AssertionError('historical feedback')
        return json.dumps(dict(kind='feasible_set',mapping='id',justification='intentional error',
               model=task['canonical_model'].replace('var int: objective =','constraint x[1]=0;\nvar int: objective =')))

class IntegrityTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.w=Path(tmp.name)
        self.p=HERE/'demo.mps'
        read_mps(self.p).write_linear(self.w/'base')
        self.case=dict(instance='demo',dzn_sha256=file_hash(self.w/'base'/'instance.dzn'),
                       reference={'status':'opt','objective':'-2'},evidence_count=0)

    def test_wrong_optimum(self):
        client=Incorrect()
        with contextlib.redirect_stdout(io.StringIO()):
            rec=run_case(self.p,self.case,self.w/'bad','D',client,{},budget=20)
        result=rec['attempts'][-1]
        self.assertEqual(client.calls,1)
        self.assertEqual(result['verification'],'PASS')
        self.assertEqual(result['original_objective'],'-1')
        self.assertFalse(result['valid'])
        self.assertEqual(result['reference_comparison']['status'],'CONTRADICTION')

    def test_lp_strength(self):
        for g,client,expected in [('D0',None,-3.5),('D',Example(),-2.)]:
            with contextlib.redirect_stdout(io.StringIO()):
                rec=run_case(self.p,self.case,self.w/g,g,client,{},budget=20)
            sol=rec['attempts'][-1]
            self.assertTrue(sol['valid'])
            self.assertEqual(sol['original_objective'],'-2')
            h=highspy.Highs()
            h.setOptionValue('output_flag',False)
            h.setOptionValue('threads',1)
            h.setOptionValue('solve_relaxation',True)
            h.readModel(str(self.w/g/f"trial-{len(rec['attempts'])}"/'model.mps'))
            h.run()
            self.assertAlmostEqual(h.getObjectiveValue(),expected)
        for a,b,y in product((0,1),repeat=3):
            self.assertEqual(a+b<=1 and max(a,b)<=y,a+b<=y)

    def test_compiler_conflict(self):
        model=read_mps(self.p)
        p=self.w/'base'/'model.mzn'
        p.write_text(p.read_text().replace('var int: objective =','constraint x[1]>=3;\nvar int: objective ='))
        with contextlib.redirect_stdout(io.StringIO()):
            r=solve_trial(model,self.p,p.parent,20)
        self.assertEqual(r['status'],'COMPILE_INFEASIBLE')
        self.assertFalse(r['highs_started'])
        self.assertFalse(r['valid'])

    def test_guard_and_dzn(self):
        original=(self.w/'base/model.mzn').read_text()
        for bad in (original.replace('offset + sum','offset + 1 + sum'),original.replace('var int: objective','include "globals.mzn";\nvar int: objective')):
            with self.assertRaises(ValueError):
                guard(original,bad)
        with self.assertRaises(RuntimeError):
            run_case(self.p,{**self.case,'dzn_sha256':'wrong'},self.w/'err','D',Example(),{},budget=20)

    def test_history(self):
        self.assertTrue(CASES)
        self.assertEqual(len(BY_NAME),len(CASES))
        for c in CASES:
            self.assertTrue(c['instance'])
            for key in ('source_sha256','dzn_sha256'):
                self.assertRegex(c[key],r'^[a-f0-9]{64}$')
            for group in ('A','C'):
                perf=c[group]['performance']
                self.assertEqual(perf['sense'],c['matrix']['sense'])
                self.assertEqual(perf['limit_seconds'],POLICY['seconds'])
                self.assertEqual([p['seconds'] for p in perf['checkpoints']],[60,POLICY['seconds']])
                for p in perf['checkpoints']:
                    self.assertIn(p['proof_status'],(None,'OPTIMAL','INFEASIBLE'))
                    if p['proof_status']=='OPTIMAL':
                        self.assertEqual(p['incumbent_status'],'verified')
                        self.assertIsNotNone(p['original_objective'])

    def test_failed_native_worker_keeps_first_attempt(self):
        def fake_subprocess(cmd,**kw):
            if '-c' in cmd:
                (kw['cwd']/'flat.fzn.json').write_text('{}')
                return subprocess.CompletedProcess(cmd,0)
            return subprocess.CompletedProcess(cmd,-9)
        client=Incorrect()
        with patch('engine.subprocess.run',side_effect=fake_subprocess), \
             patch('engine.build',return_value={'projection':[]}), contextlib.redirect_stdout(io.StringIO()):
            rec=run_case(self.p,self.case,self.w/'failed-worker','D',client,{},budget=20)
        self.assertEqual(client.calls,1)
        self.assertFalse(rec['valid'])
        self.assertEqual(len(rec['attempts']),1)
        trial=rec['attempts'][0]
        self.assertEqual(trial['status'],'ERROR')
        self.assertTrue(trial['infrastructure_error'])
        self.assertEqual(trial['interaction']['calls'],1)
        self.assertIn('-9',trial['failure_reason'])
        self.assertTrue((self.w/'failed-worker'/'report.json').is_file())

    def test_only_safe_feedback_reaches_repair(self):
        secret='/home/private/Work/secret-tool with spaces'
        problem=f'MiniZinc compilation failed (1) {secret}/model.mzn:21.3: syntax error token=private-token'
        client=Incorrect()
        with patch('engine.solve_trial',side_effect=ValueError(problem)), contextlib.redirect_stdout(io.StringIO()):
            run_case(self.p,self.case,self.w/'repair','D',client,{},budget=20)
        self.assertEqual(client.calls,2)
        prompt=(self.w/'repair/input/llm/attempt-002/prompt.json').read_text()
        self.assertIn('syntax error near model.mzn:21.3',prompt)
        self.assertNotIn('private',prompt)
        self.assertNotIn('private',repair_hint(f'Could not run official checker: {secret}'))

    @unittest.skipUnless(hasattr(signal,'setitimer'),'POSIX timer required')
    def test_export_watchdog_releases_timer_and_files(self):
        folder=self.w/'base'
        old=signal.getsignal(signal.SIGALRM)
        def compile_stub(cmd,**kw):
            (folder/'flat.fzn.json').write_text('{}')
            return subprocess.CompletedProcess(cmd,0)
        def slow_build(*args,**kw):
            time.sleep(2)
            self.fail('export timer failed to interrupt the worker')
        with patch('engine.subprocess.run',side_effect=compile_stub) as runner, \
             patch('engine.build',side_effect=slow_build), contextlib.redirect_stdout(io.StringIO()):
            result=solve_trial(read_mps(self.p),self.p,folder,.1)
        self.assertTrue(result['watchdog'])
        self.assertFalse(result['highs_started'])
        self.assertEqual(runner.call_count,1)
        self.assertFalse((folder/'flat.fzn.json').exists())
        self.assertEqual(signal.getsignal(signal.SIGALRM),old)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0],0)

    def test_native_import_counts_against_elapsed_time(self):
        original=builtins.__import__
        spent=[0.]
        def importer(name,*args,**kwargs):
            if name=='highspy':
                spent[0]=2.5
            return original(name,*args,**kwargs)
        fake=dict(seconds=3.,input_seconds=.1,applied_options={'time_limit':1},progress=[{'seconds':1.}])
        with contextlib.chdir(self.w), patch('sys.argv',['highs_worker.py','0','10']), \
             patch('mip_to_cp.mip_baseline.solve_mip',return_value=fake) as solve, \
             patch('time.monotonic',side_effect=lambda:spent[0]), patch('builtins.__import__',side_effect=importer):
            runpy.run_path(str(HERE/'highs_worker.py'))
        self.assertEqual(solve.call_args.kwargs['seconds'],7.5)
        native=json.loads((self.w/'native.json').read_text())
        self.assertEqual(native['seconds'],5.5)
        self.assertEqual(native['progress'][0]['seconds'],3.5)

if __name__=='__main__':unittest.main()
