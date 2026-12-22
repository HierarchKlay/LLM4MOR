"""No-network regression fixture, independent from the fixed cohort."""
import json, tempfile, contextlib,io
from pathlib import Path
from engine import HERE,run_case,file_hash,read_mps,emit

class Example:
    model='offline-fixture'
    def __init__(self):
        self.calls=0
    def chat(self,messages,temperature):
        self.calls+=1
        task=json.loads(messages[1]['content'])
        assert not {'A','C','reference','history','previous_score'}.intersection(task)
        if self.calls==1:
            return '{"query":{"kind":"rows","start":1,"count":3}}'
        if self.calls==2:
            assert len(messages)==4
            return '{"invalid": false}'
        assert 'repair' in task and len(messages)==2
        s=task['canonical_model']
        edit='constraint x[1]+x[2] <= x[3];\n'
        return json.dumps(dict(kind='feasible_set',mapping='Identity',
            justification='At most one option can be selected, so the sum equals the maximum for binary choices.',
            model=s.replace('var int: objective =', edit+'var int: objective =')))

def demo():
    with tempfile.TemporaryDirectory() as tmp,contextlib.redirect_stdout(io.StringIO()):
        w=Path(tmp)
        p=HERE/'demo.mps'
        read_mps(p).write_linear(w/'base')
        case=dict(instance='demo',dzn_sha256=file_hash(w/'base'/'instance.dzn'),
                  reference={'status':'opt','objective':'-2'},evidence_count=0)
        mock=Example()
        for g in ('D0','D'):
            result=run_case(p,case,w/g,g,mock if g=='D' else None,{},budget=20)
            r=result['attempts'][-1]
            if not (r['valid'] and r['status']=='OPTIMAL' and r.get('original_objective')=='-2' and
                    r['verification']=='PASS' and r['official_checker']['accepted'] and
                    r['performance']['checkpoints'][-1]['proof_status']=='OPTIMAL' and
                    r['model_changed']==(g=='D')):
                raise RuntimeError('本地编译或回验失败 '+str(r.get('failure_reason',r.get('diagnostic'))))
        if mock.calls!=3:
            raise RuntimeError('查询或修复流程自检失败')
    emit('离线自检通过 · 固定样例改写与直译均得 −2，原模型回验通过。未连接 API。')
