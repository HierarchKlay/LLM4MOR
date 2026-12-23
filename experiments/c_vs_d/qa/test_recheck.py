"""Upgrade a synthetic campaign and verify that a local recheck makes no API request.

python3 qa/test_recheck.py previous.pyz new.pyz --kit ~/Work/tools/mipcp-linux-x64
"""
import argparse
import csv
import io
import json
from pathlib import Path
import tempfile
import threading
from zipfile import ZipFile

from test_office import MockHandler, HTTPServer, NAMES, fixture, running

LINEAR = """predicate cap(var int: a, var int: b, var int: c) = a+b<=c;
constraint cap(x[1],x[2],x[3]);
"""
PRODUCT = """function var int: joint(var int: a, var int: b) = a*b;
constraint joint(x[1],x[2]) = 0;
"""


class Replies(MockHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.prompts.append(body['messages'][0]['content'])
        task = json.loads(body['messages'][1]['content'])
        snippet = self.server.snippets.pop(0)
        model = task['canonical_model'].replace('var int: objective', snippet+'var int: objective')
        reply = dict(kind='feasible_set', mapping='identity', justification='synthetic case', model=model)
        data = json.dumps({'choices':[{'message':{'content':json.dumps(reply)}}]}).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def check(work, api, old, new, kit):
    previous = fixture(work,old,kit)
    app = work/'updated.pyz'
    with ZipFile(new) as src, ZipFile(previous) as archive, ZipFile(app,'w') as dest:
        for k in src.namelist():
            dest.writestr(k,(archive if k in ('cases.json','review.json') else src).read(k))
        prompt = src.read('mip_prompt.txt').decode()
    api.prompts,api.errors = [],[]
    api.release=threading.Event()
    api.snippets = ['',LINEAR,LINEAR,PRODUCT,PRODUCT,LINEAR,LINEAR]
    tag='upgrade'
    with running(previous,api,tag) as desk:
        desk.start('selected',names=NAMES[:3])
        rows = desk.idle()['rows']
        assert rows[0]['D']['valid'] and not rows[1]['D']['valid'] and not rows[2]['D']['valid']
        assert len(api.prompts)==5
    root=work/'mip-rewrite-runs'/tag
    saved=root/'D'/NAMES[0]
    blocked=root/'D'/NAMES[1]
    current=blocked/'current.json'
    record=json.loads(current.read_text())
    original=blocked/record['directory']
    frozen=[root/'campaign.json']+[p for d in (original,saved) for p in d.rglob('*') if p.is_file()]
    before={p:p.read_bytes() for p in frozen}
    request=dict(instance=NAMES[1],submission=1)
    with running(app,api,tag) as desk:
        rows=desk.idle()['rows']
        assert rows[0]['D']['valid'] and rows[0]['D']['d_validation']=='source_v2'
        assert rows[1]['D']['can_recheck'] and rows[2]['D']['can_recheck']
        desk.post('/recheck',dict(instance=NAMES[0],submission=1),400)
        desk.post('/recheck',dict(request,submission=0),400)
        desk.start('selected',names=[NAMES[0]],status=400)
        candidate=original/'input/llm/attempt-002/candidate.mzn'
        data=candidate.read_bytes()
        candidate.write_bytes(data+b'% unexpected edit')
        desk.post('/recheck',request,400)
        assert json.loads(current.read_text())==record
        candidate.write_bytes(data)
        desk.post('/recheck',request)
        state=desk.idle()
        result=state['rows'][1]['D']
        assert result['valid'] and result['rechecked'] and not result['can_recheck'],state['notice']
        assert result['attempt']==2 and result['submission']==2 and result['helpers']==['predicate']
        assert result['compiled']['n_flat_constraints']>0
        assert state['paired']['300']['rows'][NAMES[1]]['code']=='both'
        desk.post('/recheck',dict(request,submission=2),400)
        desk.post('/recheck',dict(instance=NAMES[2],submission=1))
        other=desk.idle()['rows'][2]['D']
        assert not other['valid'] and other['failure_stage']=='flat_zinc' and other['flat_primitive']=='int_times'
        assert len(api.prompts)==5
        assert 'D_rechecked' in desk.get('/pairs.csv')
        report=json.loads(desk.get('/summary.json'))
        assert report['cases'][1]['D']['protocol']['prompt_sha256']==record['protocol']['prompt_sha256']
        assert 'directory' not in report['cases'][1]['D']['recheck']
        desk.start('failed')
        assert desk.idle()['rows'][2]['D']['valid'] and len(api.prompts)==6
        desk.start('all')
        assert desk.idle()['rows'][3]['D']['valid'] and len(api.prompts)==7
        assert api.prompts[5:]==[prompt,prompt]
    with running(app,api,tag) as desk:
        assert desk.idle()['paired']['300']['summary']['paired']==4
        detail=desk.post('/detail',dict(instance=NAMES[1]))['D']
        assert len(detail)==2 and LINEAR in detail[-1]['model'] and detail[-1]['rechecked']
        assert json.loads(detail[-1]['calls'][0]['input'])[0]['content']==api.prompts[2]
        rows=list(csv.DictReader(io.StringIO(desk.get('/pairs.csv'))))
        assert rows[0]['D_validation']=='source_v2' and rows[1]['D_rechecked']=='True'
        assert all(r['D_validation']=='flat_zinc_v1' for r in rows[1:4])
        assert len(api.prompts)==7
    assert all(p.read_bytes()==raw for p,raw in before.items())
    print('PASS · frozen successes, archived model integrity, isolated local recheck, nonlinear refusal, retry, resume, CSV and JSON')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('previous',type=Path)
    parser.add_argument('app',type=Path)
    parser.add_argument('--kit',required=True,type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as temp, HTTPServer(('127.0.0.1',0),Replies) as api:
        threading.Thread(target=api.serve_forever,daemon=True).start()
        try:
            check(Path(temp),api,args.previous.resolve(),args.app.resolve(),args.kit.resolve())
        finally:
            api.shutdown()
