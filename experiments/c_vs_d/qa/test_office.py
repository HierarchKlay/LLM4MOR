"""Offline end-to-end test for the packaged workbench, using only demo.mps.

python3 qa/test_office.py path/to/workbench.pyz --kit ~/Work/tools/mipcp-linux-x64
All inputs, history, credentials and API replies below are synthetic. No office
data directory, environment keys, browser, account, or live API are used.
"""
import argparse
from contextlib import contextmanager
import csv
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import ZipFile, ZIP_DEFLATED


NAMES = ['mock-case-%03d' % i for i in range(1, 109)]
SECRET = 'mock-' + secrets.token_hex(16)
COMMENT = 'private-fixture-justification'
ARCHIVE_ONLY = 'expert-model-held-out'
HISTORY_ONLY = 'historical-rationale-held-out'
OPENER = build_opener(ProxyHandler({}))


def synthetic_history():
    proof = dict(proof_status='OPTIMAL', incumbent_status='verified', original_objective='-2',
                 original_bound='-2', relative_gap=0., absolute_gap=0.)
    return dict(status='OPTIMAL', verification='PASS', original_objective='-2', original_bound='-2',
                kind='feasible_set', model_changed=True, seconds=2., proof_seconds=1.9,
                solve_seconds=1.8, generation_seconds=1., official_checker={'accepted': True},
                reference_comparison={'status': 'MATCH'}, performance=dict(
                    sense='min', limit_seconds=300, checkpoints=[dict(proof, seconds=n) for n in (60, 300)]))


def fixture(work, package, kit):
    (work / 'tools').mkdir()
    (work / 'tools/mipcp-linux-x64').symlink_to(kit, target_is_directory=True)
    data = work / 'data/miplib2017'
    (data / 'instances').mkdir(parents=True)
    (data / 'index').mkdir()
    app = work / 'fixture.pyz'
    with ZipFile(package) as src, ZipFile(app, 'w', compression=ZIP_DEFLATED) as dst:
        demo = src.read('demo.mps')
        for name in src.namelist():
            if name not in ('cases.json', 'review.json'):
                dst.writestr(name, src.read(name))
        dst.writestr('review.json', json.dumps({
            NAMES[0]: dict(source_sha256=hashlib.sha256(demo).hexdigest(), files=1,
                           sha256=hashlib.sha256(b"solve minimize objective;").hexdigest(),
                           claim=dict(kind="feasible_set", mapping="x", justification=HISTORY_ONLY),model="solve minimize objective;"),
            NAMES[1]: dict(source_sha256='mismatch', files=1, justification=HISTORY_ONLY)}))
        for name in NAMES[:4]:
            (data / 'instances' / (name + '.mps')).write_bytes(demo)
        # Read only the shipped parser. Derive the fixture's DZN hash independently
        # from its raw MPS hash so the normal integrity checks remain enabled.
        subprocess.run([kit / 'python/bin/python3', '-IB', '-c',
                        'import sys, pathlib; sys.path.insert(0, sys.argv[1]); '
                        'from mip_to_cp.mps import read_mps; '
                        'read_mps(pathlib.Path(sys.argv[2])).write_linear(pathlib.Path("canonical"))',
                        package, data / 'instances' / (NAMES[0] + '.mps')], check=True, cwd=work)
        dzn = (work / 'canonical/instance.dzn').read_bytes()
        matrix = dict(sense='min', n_variables=3, n_constraints=3, n_nonzeros=6,
                      n_binary=3, objective_scale=1, objective_nonzeros=3, derived_bound_count=0)
        cases = [dict(instance=name, id='case_%02d' % i, tier='P2', subtier='P2b',
                      source_sha256=hashlib.sha256(demo).hexdigest(),
                      dzn_sha256=hashlib.sha256(dzn).hexdigest(),
                      reference={'status': 'opt', 'objective': '-2'}, matrix=matrix,
                      A=synthetic_history(), C=synthetic_history(), evidence_count=1)
                 for i, name in enumerate(NAMES, 1)]
        dst.writestr('cases.json', json.dumps(cases))
    with (data / 'index/MIPLIB2017_index.csv').open('w', encoding='utf-8', newline='') as handle:
        rows = csv.writer(handle)
        rows.writerow(['实例', '二元变量数', '一般整数变量数', '连续变量数', '约束数', 'Benchmark_v2',
                       '有建模源码或同族模板', '可由AMPL读取', 'AMPL有对应实例数据', '有MiniZinc源码',
                       '有问题描述', '源码在models.zip中的位置'])
        for name in NAMES:
            rows.writerow([name, 3, 0, 0, 3, 1, 1, 1, 0, 1, 0, 'task.mod|heldout.mzn'])
    with ZipFile(data / 'models.zip', 'w', compression=ZIP_DEFLATED) as archive:
        archive.writestr('task.mod', 'var activation binary;\n' + '# padding\n' * 2000
                         + '# query-only-token\n' + '# padding\n' * 1000 + 'end;\n')
        archive.writestr('heldout.mzn', '% ' + ARCHIVE_ONLY + '\nsolve satisfy;')
    return app


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        server = self.server
        try:
            assert self.headers.get('Authorization') == 'Bearer ' + SECRET
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert self.path in ('/v1/chat/completions', '/v1/responses')
            messages = body.get('messages') or body['input']
            user = messages[1]['content']
            if 'canonical_model' not in user:
                assert 'ok' in user and 'true' in user and len(user) < 160
                server.probes += 1
                answer = {'ok': True}
            else:
                task = json.loads(user)
                assert not {'A', 'C', 'history', 'reference', 'previous_score'} & task.keys()
                assert not any(s in str(messages) for s in (SECRET, ARCHIVE_ONLY, HISTORY_ONLY,
                                                          'mock-case-', 'task.mod'))
                if len(messages) == 2:
                    server.tasks.append(task)
                    if server.reject:
                        self.send_error(401)
                        return
                    server.arrived.set()
                    assert server.release.wait(12), 'Test client did not release the request'
                    if server.source:
                        file = task['supplemental_evidence']['files'][0]
                        assert 'query-only-token' not in file['text']
                        answer = {'query': {'kind': 'source', 'source': file['source'],
                                            'offset': 20000, 'count': 100}}
                    elif server.malformed and 'repair' not in task:
                        answer = {'invalid': True}
                    else:
                        answer = {'query': {'kind': 'rows', 'start': 1, 'count': 3}}
                else:
                    result = json.loads(messages[-1]['content'])
                    assert result['remaining_queries'] == 3
                    if server.source:
                        assert 'query-only-token' in json.loads(result['result'])['text']
                    else:
                        assert 'PICK' in result['result'] and 'LINKB' in result['result']
                    cut = 'constraint x[1]+x[2] <= x[3];\n'
                    model = task['canonical_model'].replace('var int: objective', cut + 'var int: objective')
                    answer = dict(kind='feasible_set', mapping='Identity', justification=COMMENT, model=model)
            content = json.dumps(answer)
            response = ({'output_text': content} if self.path.endswith('/responses') else
                        {'choices': [{'message': {'content': content}}]})
            encoded = json.dumps(response).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
        except Exception as exc:
            server.errors.append(repr(exc))
            self.send_error(400)


class Office:
    def __init__(self, port, model_api):
        self.url = f'http://127.0.0.1:{port}'
        self.api = model_api
        self.settings = dict(base_url=f'http://127.0.0.1:{model_api.server_port}/v1',
                             key=SECRET, wire='chat', model='mock-model')
        self.token = ''

    def get(self, path):
        with OPENER.open(self.url + path, timeout=10) as resp:
            return resp.read().decode('utf-8-sig')

    def post(self, path, payload, status=200, authorized=True):
        request = Request(self.url + path, data=json.dumps(payload).encode(), headers={
            'Content-Type': 'application/json', 'X-Local-Token': self.token if authorized else ''})
        try:
            response = OPENER.open(request, timeout=20)
        except HTTPError as exc:
            response = exc
        with response:
            data = json.load(response)
            assert response.code == status and data['ok'] == (status == 200), (path, response.code, data)
            return data

    def start(self, mode, status=200, **params):
        return self.post('/start', {**self.settings, 'group': 'D', 'mode': mode, **params}, status)

    def idle(self):
        for _ in range(300):
            assert not self.api.errors, self.api.errors
            state = json.loads(self.get('/state'))
            if not state['running']:
                return state
            time.sleep(.1)
        raise AssertionError('Workbench did not finish in 30 seconds')


@contextmanager
def running(app, api, tag='smoke'):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    work = app.parent
    desk = Office(port, api)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('LLM_', 'OPENAI_')) and not k.lower().endswith('_proxy')}
    env.update(HOME=str(work), NO_PROXY='*')
    proc = subprocess.Popen([sys.executable, app, '--work', work, '--port', str(port), '--tag', tag],
                            cwd=work, env=env, start_new_session=True)
    try:
        for _ in range(300):
            assert proc.poll() is None, 'Workbench stopped during startup'
            try:
                page = desk.get('/')
                break
            except OSError:
                time.sleep(.1)
        else:
            raise AssertionError('Workbench did not start in 30 seconds')
        desk.token = re.search(r"""const\s+token\s*=\s*['"]([a-f0-9]+)['"]""", page)[1]
        assert len(desk.token) == 48
        yield desk
    finally:
        api.release.set()
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGINT)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise


def exercise(app, api):
    with running(app, api) as desk:
        state = desk.idle()
        assert len(state['rows']) == 108 and sum(r['ready'] for r in state['rows']) == 4
        assert all(not r.get('D') and 'D0' not in r for r in state['rows'])
        desk.post('/start', {}, 403, authorized=False)
        desk.post('/detail', dict(instance=NAMES[0]), 403, authorized=False)
        assert desk.post('/detail', dict(instance=NAMES[1]))['C'] is None
        desk.start('all', 400, group='D0')
        desk.start('selected', 400, names=[])
        desk.post('/preview', {'instance': '../demo.mps', 'context': 'matched'}, 400)
        for mode in ('matched', 'extended'):
            response = desk.post('/preview', dict(instance=NAMES[0], context=mode))
            preview = response['task']
            assert response['alignment']=={'files':True}, response['alignment']
            assert ARCHIVE_ONLY not in str(response) and HISTORY_ONLY not in str(response)
            assert len(preview['supplemental_evidence']['files']) == 1
            if mode == 'matched':
                expected = preview
        assert not api.tasks and not api.probes
        for wire in ('chat', 'responses'):
            probe = desk.post('/probe', dict(desk.settings, wire=wire))
            assert SECRET not in str(probe)
        assert not api.tasks and api.probes == 2
        desk.start('selected', names=NAMES[:1], context='matched')
        rows = desk.idle()['rows']
        assert api.tasks == [expected] and rows[0]['D']['proof'] == 'OPTIMAL', rows[0]['D']
        assert rows[0]['D']['alignment']=={'files':True}
        summary = json.loads(desk.get('/summary.json'))
        assert summary['cases'][0]['D']['alignment']=={'files':True}
        detail = desk.post('/detail', dict(instance=NAMES[0]))
        assert detail['C']['claim']['justification'] == HISTORY_ONLY
        assert len(detail['D']) == 1 and detail['D'][0]['justification'] == COMMENT
        calls = detail['D'][0]['calls']
        assert len(calls) == 2 and json.loads(calls[0]['output'])['query']['kind'] == 'rows'
        assert 'PICK' in calls[1]['input'] and COMMENT in calls[1]['output']
        assert SECRET not in str(detail) and HISTORY_ONLY not in str(detail['D'])
        assert all(r['D'] is None for r in rows[1:])
        desk.start('selected', 400, names=NAMES[:1])
        desk.start('all', 400, context='extended')
        desk.start('all', 400, model='other')
        assert len(api.tasks) == 1

        # Hold the second case at the mock gateway until the stop flag is set.
        api.arrived.clear()
        api.release.clear()
        desk.start('all')
        assert api.arrived.wait(10)
        desk.start('all', 400)
        desk.post('/stop', {})
        api.release.set()
        state = desk.idle()
        assert state['paired']['300']['summary']['paired'] == 2
        assert len(api.tasks) == 2

        api.reject = True
        desk.start('all')
        state = desk.idle()
        assert len(api.tasks) == 3 and state['notice']
        for sec in ('60', '300'):
            s = state['paired'][sec]['summary']
            assert (s['paired'], s['failed'], s['pending'], s['not_ready']) == (2, 1, 1, 104), s

    # A fresh process must recover the failed case and preserve completed work.
    with running(app, api) as desk:
        api.reject = False
        desk.start('failed')
        assert desk.idle()['paired']['300']['summary']['paired'] == 3
        api.malformed = True
        desk.start('all')
        state = desk.idle()
        assert len(api.tasks) == 6 and 'repair' in api.tasks[-1]
        trials = desk.post('/detail', dict(instance=NAMES[3]))['D']
        assert len(trials) == 2 and trials[0]['status'] == 'ERROR' and trials[1]['status'] == 'OPTIMAL'
        assert 'repair' in trials[1]['calls'][0]['input']
        assert state['paired']['300']['summary']['both'] == 4
        desk.start('all', 400)
        desk.start('failed', 400)
        summary, text = desk.get('/summary.json'), desk.get('/pairs.csv')
        exported = json.loads(summary)['cases']
        assert len(exported) == 108 and all('D0' not in r for r in exported)
        assert exported[2]['D']['submission'] == 2
        assert len(exported[3]['D']['attempts']) == 2
        assert exported[0]['D']['attempts'][0]['interaction']['lookups'] == 1
        assert exported[0]['D']['attempts'][0]['checker_accepted'] is True
        assert len(list(csv.reader(io.StringIO(text)))) >= 109 and NAMES[0] in text
        for private in ('127.0.0.1', SECRET, COMMENT, HISTORY_ONLY, 'canonical_model',
                        str(app.parent), 'activation binary'):
            assert private not in summary + text, private

    with running(app, api, 'source') as desk:
        api.source = True
        desk.start('selected', names=NAMES[:1], context='extended', wire='responses')
        assert desk.idle()['paired']['300']['summary']['both'] == 1
        assert api.tasks[-1] == preview
        assert 'query-only-token' not in desk.get('/summary.json')

    for path in (app.parent / 'mip-rewrite-runs').rglob('*'):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pyz', type=Path)
    parser.add_argument('--kit', type=Path, default=Path.home() / 'Work/tools/mipcp-linux-x64')
    args = parser.parse_args()
    if not __debug__:
        parser.error('Run tests without -O')
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(('127.0.0.1', 0), MockHandler) as api:
        app = fixture(Path(tmp), args.pyz.resolve(), args.kit.expanduser().resolve())
        api.tasks, api.errors, api.probes = [], [], 0
        api.reject = api.malformed = api.source = False
        api.arrived, api.release = threading.Event(), threading.Event()
        api.release.set()
        threading.Thread(target=api.serve_forever, daemon=True).start()
        try:
            exercise(app, api)
        finally:
            api.shutdown()
    print('PASS · Offline packaged HTTP, preview, probe, lookup, pause, recovery and privacy checks')


if __name__ == '__main__':
    main()
