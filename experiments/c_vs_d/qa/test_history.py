"""Exercise historical A/C links on disposable, synthetic office fixtures.

python3 -B qa/test_history.py ./llm4mor-cd.pyz --kit ~/Work/tools/mipcp-linux-x64
"""
import argparse
import csv
import hashlib
from http.server import HTTPServer
import io
import json
from pathlib import Path
import tempfile
import threading
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request
from zipfile import ZipFile

if __package__:
    from . import test_add as manual, test_office as office
else:
    import test_add as manual
    import test_office as office


FIRST, SECOND = 'renamed-alpha', 'renamed-beta'
ORIGINAL, ALTERNATE, LATER = 'oldname', 'other-historical-name', 'oldname-beta'
CANARIES = (office.SECRET, office.HISTORY_ONLY, 'private-archive.example', '/old/home/experiment')


def check_private(obj):
    text = str(obj)
    for value in CANARIES:
        assert value not in text, 'History contained a field outside the allowlist'


def observation(group, value, duration):
    run = office.synthetic_history()
    run.update(seconds=duration, proof_seconds=duration - .1, solve_seconds=duration - .2,
               original_objective=value, original_bound=value, objective=int(value),
               bound=int(value), diagnostic=office.HISTORY_ONLY)
    for point in run['performance']['checkpoints']:
        point.update(original_objective=value, original_bound=value)
    run['official_checker']['diagnostic'] = office.HISTORY_ONLY
    if group == 'A':
        run.update(backend='HiGHS', version='1.16.1', solver_status='kOptimal')
        for key in ('kind', 'model_changed', 'generation_seconds'):
            run.pop(key)
    else:
        run.update(backend='MiniZinc + CP-SAT', solver_version='9.15', attempt=1,
                   solver_status='OPTIMAL_SOLUTION', flatten_seconds=.1,
                   bound_scope='candidate_model_in_original_units', justification=office.HISTORY_ONLY,
                   mapping=office.HISTORY_ONLY, directory='C-structured/attempt-001')
    return run


def report(item, original, value, seconds=3., source='llm'):
    groups = dict(A=observation('A', value, 5.), C=observation('C', value, seconds))
    return dict(instance=original, source='/old/home/experiment/' + original + '.mps',
                source_sha256=item['source_sha256'], dzn_sha256=item['dzn_sha256'],
                matrix=item['matrix'], groups=groups, status='COMPLETED', limit_seconds=300,
                workers=1, input_mode='blind', candidate_source=source, llm_model='mock-model',
                candidate_generation_seconds=1., attempts=[groups['C']], evidence=[],
                api_key=office.SECRET, base_url='https://private-archive.example/v1',
                protocol=dict(clock='engine_input_wall', seconds=300, workers=1, jobs=1, seed=0,
                              relative_gap_limit=0, absolute_gap_limit=0, matrix_context='summary',
                              cp_search='free', baseline_feedback=False, wire_api='chat',
                              checkpoints=[60], log_level='detail', knowledge='classic'))


def archived(work, batch, obj):
    path = work / 'runs' / batch / obj['instance'] / 'report.json'
    path.parent.mkdir(parents=True)
    path.write_bytes(json.dumps(obj).encode())
    return path


def send_file(desk, name, obj, *, forbidden=False, reject=False):
    payload = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    req = Request(desk.url + '/history/file?' + urlencode(dict(instance=name)), data=payload,
                  headers={'Content-Type': 'application/octet-stream',
                           'X-Local-Token': '' if forbidden else desk.token})
    try:
        response = office.OPENER.open(req, timeout=15)
    except HTTPError as exc:
        response = exc
    with response:
        result = json.load(response)
        check_private(result)
        if forbidden:
            assert response.code == 403 and not result['ok']
        elif reject:
            assert not result.get('options') and (
                (response.code == 400 and not result['ok']) or
                (response.code == 200 and result['issues'])), result
        else:
            assert response.code == 200 and result['ok'], result
        return result.get('options', [])


def link(desk, name, option, arms='AC', status=200):
    result = desk.post('/history/link', dict(instance=name, id=option['id'], arms=arms), status)
    check_private(result)


def unlink(desk, name, arms):
    result = desk.post('/history/unlink', dict(instance=name, arms=arms))
    check_private(result)


def snapshot(desk):
    state = desk.idle()
    check_private(state)
    return manual.indexed_rows(state)


def check_summary(desk, fixed, expected):
    raw, text = desk.get('/summary.json'), desk.get('/pairs.csv')
    check_private(raw + text)
    data = json.loads(raw)
    items = {r['instance']: r for r in data['cases']}
    assert {n: r for n, r in items.items() if not r['extra']} == fixed
    extra = [r for r in csv.DictReader(io.StringIO(text)) if r['cohort'] == 'extra']
    assert len(extra) == 4
    for cutoff in ('60', '300'):
        block = data['paired'][cutoff]
        assert block['cohorts']['fixed']['planned'] == len(fixed)
        assert block['cohorts']['extra']['paired'] == len(expected), block['cohorts']['extra']
        for name, (original, value) in expected.items():
            row = block['rows'][name]
            assert row['code'] == 'both' and row['C']['objective'] == row['D']['objective'] == value, row
            exported = next(r for r in extra if r['instance'] == name and r['seconds'] == cutoff)
            assert exported['C_original'] == original and exported['C_source'] == 'linked', exported
    return items


def exercise(app, api):
    work = app.parent
    with ZipFile(app) as archive:
        demo = archive.read('demo.mps')
    payloads = {FIRST: demo.replace(b'-6 ', b'-7 '), SECOND: demo.replace(b'-6 ', b'-8 ')}
    with office.running(app, api, 'historical') as desk:
        fixed = {r['instance']: r for r in json.loads(desk.get('/summary.json'))['cases']}
        for name, raw in payloads.items():
            manual.upload(desk, name + '.mps', raw, expect=name)
        items = check_summary(desk, fixed, {})
        for name, raw in payloads.items():
            assert items[name]['source_sha256'] == hashlib.sha256(raw).hexdigest()
        assert items[FIRST]['dzn_sha256'] != items[SECOND]['dzn_sha256']
        selected = report(items[FIRST], ORIGINAL, '-3', source='live_llm')
        other = report(items[FIRST], ALTERNATE, '-3', seconds=7.)
        later = report(items[SECOND], LATER, '-4')
        # A matching filename alone is insufficient, even if all dimensions agree.
        spoof = report(items[SECOND], FIRST, '-4')
        paths = [archived(work, batch, obj) for batch, obj in (
            ('old-batch', selected), ('other-batch', other), ('unrelated-batch', spoof))]
        saved = {p: p.read_bytes() for p in paths}

        desk.post('/history/scan', dict(instance=FIRST), 403, authorized=False)
        desk.post('/history/scan', dict(instance=office.NAMES[0]), 400)
        send_file(desk, SECOND, later, forbidden=True)
        send_file(desk, FIRST, spoof, reject=True)
        send_file(desk, FIRST, b'{', reject=True)
        send_file(desk, FIRST, dict(selected, dzn_sha256=items[SECOND]['dzn_sha256']), reject=True)
        for changes in (dict(workers=2), dict(seconds=600), dict(baseline_feedback=True)):
            altered = dict(selected, protocol={**selected['protocol'], **changes})
            assert [o['arms'] for o in send_file(desk, FIRST, altered)] == ['A']
        options = desk.post('/history/scan', dict(instance=FIRST))
        check_private(options)
        choices = {o['original']: o for o in options['options']}
        assert len(options['options']) == 2 and set(choices) == {ORIGINAL, ALTERNATE}, options
        choice = choices[ORIGINAL]
        assert choice['arms'] == 'AC' and choice['batch'] == 'old-batch' and choice['match']
        assert choice['C']['seconds'] == 3 and choices[ALTERNATE]['C']['seconds'] == 7
        assert choice['A']['status'] == 'OPTIMAL' and choice['C']['limit'] == 300
        assert snapshot(desk)[FIRST]['C'] is None and not api.tasks
        link(desk, SECOND, choice, status=400)
        link(desk, FIRST, choice)
        link(desk, FIRST, choice, status=400)
        first = snapshot(desk)[FIRST]
        assert first['D'] is None and first['A']['seconds'] == 5 and first['C']['seconds'] == 3
        assert all(first['history'][g]['original'] == ORIGINAL for g in 'AC')
        assert all(first['history'][g]['linked_at'] for g in 'AC')
        assert not api.tasks and not api.probes
        desk.start('selected', 400, names=[FIRST], group='C')
        # Linked C must suppress generation even on a CD request. D must
        # receive exactly the same blind input that the local preview shows.
        preview = desk.post('/preview', dict(instance=FIRST, group='D'))
        check_private(preview)
        desk.start('selected', group='CD', names=[FIRST])
        done = snapshot(desk)[FIRST]
        assert done['D']['proof'] == 'OPTIMAL' and done['C'] == first['C']
        assert api.tasks == [preview['task']]
        assert ORIGINAL not in str(api.tasks) and 'old-batch' not in str(api.tasks)
        paired = {FIRST: (ORIGINAL, '-3')}
        check_summary(desk, fixed, paired)

        # Link a second historical report only after D has already finished.
        desk.start('selected', group='D', names=[SECOND])
        second = snapshot(desk)[SECOND]
        assert second['C'] is None and second['D']['proof'] == 'OPTIMAL'
        inherited = report(items[SECOND], 'routed', '-4', source='routed_highs')
        groups = inherited['groups']
        groups['C'] = dict(groups['A'], inherited_from='A', kind='keep_mip', model_changed=False)
        inherited.update(attempts=[], candidate_generation_seconds=0.)
        only = send_file(desk, SECOND, inherited)
        assert len(only) == 1 and only[0]['arms'] == 'A', only
        link(desk, SECOND, only[0], 'C', status=400)
        link(desk, SECOND, only[0], 'A')
        assert snapshot(desk)[SECOND]['C'] is None
        manual_options = send_file(desk, SECOND, later)
        assert len(manual_options) == 1 and 'C' in manual_options[0]['arms'], manual_options
        link(desk, SECOND, manual_options[0], 'C')
        linked = snapshot(desk)[SECOND]
        assert linked['history']['C']['original'] == LATER
        assert linked['history']['A']['original'] == 'routed'
        assert linked['D']['seconds'] == second['D']['seconds']
        paired[SECOND] = (LATER, '-4')
        linked_report = check_summary(desk, fixed, paired)
        assert len(api.tasks) == 2 and not api.errors
        # No changes to a source report. Simulate removal of the old runs
        # between launches by deleting only the synthetic files created above.
        for path, data in saved.items():
            assert path.read_bytes() == data
            path.unlink()

    with office.running(app, api, 'historical') as desk:
        rows = snapshot(desk)
        assert rows[FIRST]['history'] == done['history']
        assert rows[SECOND]['history'] == linked['history']
        assert check_summary(desk, fixed, paired) == linked_report
        desk.start('selected', 400, names=[FIRST, SECOND], group='CD')
        unlink(desk, FIRST, 'C')
        first = snapshot(desk)[FIRST]
        assert first['C'] is None and first['A'] == done['A']
        assert first['D']['seconds'] == done['D']['seconds']
        paired.pop(FIRST)
        check_summary(desk, fixed, paired)
        opt = send_file(desk, FIRST, selected)[0]
        link(desk, FIRST, opt, 'C')
        paired[FIRST] = (ORIGINAL, '-3')
        check_summary(desk, fixed, paired)
        unlink(desk, SECOND, 'AC')
        second = snapshot(desk)[SECOND]
        assert second['A'] is None and second['C'] is None and second['D']['proof'] == 'OPTIMAL'
        paired.pop(SECOND)
        check_summary(desk, fixed, paired)
        # An already-linked C must not acquire the local D model just because
        # it appears in this batch's export. Nested links must be rejected.
        other_model = dict(later, llm_model='other-deployment')
        link(desk, SECOND, send_file(desk, SECOND, other_model)[0])
        check_summary(desk, fixed, paired)
        reexport = json.loads(desk.get('/summary.json'))
        unlink(desk, SECOND, 'AC')
        send_file(desk, SECOND, reexport, reject=True)
        assert len(api.tasks) == 2 and not api.errors
        # An unrelated link on A does not invalidate a locally generated C.
        link(desk, SECOND, send_file(desk, SECOND, later)[0], 'A')
        desk.start('selected', names=[SECOND], group='C')
        assert snapshot(desk)[SECOND]['C']['proof'] == 'OPTIMAL'
        mixed = json.loads(desk.get('/summary.json'))
        choices = send_file(desk, SECOND, mixed)
        assert [o['arms'] for o in choices] == ['C'], choices
        link(desk, SECOND, choices[0], 'C', status=400)
        assert len(api.tasks) == 3 and not api.errors
    for path in (work / 'mip-rewrite-runs').rglob('*.json'):
        check_private(path.read_text(encoding='utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pyz', type=Path)
    parser.add_argument('--kit', type=Path, default=Path.home() / 'Work/tools/mipcp-linux-x64')
    args = parser.parse_args()
    if not __debug__:
        parser.error('Run tests without -O')
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(('127.0.0.1', 0), office.MockHandler) as api:
        app = office.fixture(Path(tmp), args.pyz.resolve(), args.kit.expanduser().resolve())
        api.tasks, api.errors, api.probes = [], [], 0
        api.reject = api.malformed = api.source = False
        api.arrived, api.release = threading.Event(), threading.Event()
        api.release.set()
        threading.Thread(target=api.serve_forever, daemon=True).start()
        try:
            exercise(app, api)
        finally:
            api.shutdown()
    print('PASS · Historical A/C links, report selection, blind D, persistence and unlink')


if __name__ == '__main__':
    main()
