"""Exercise manual cohort extension against a packaged workbench, entirely offline.

python3 -B qa/test_add.py ./llm4mor-cd.pyz --kit ~/Work/tools/mipcp-linux-x64

Only the synthetic history from test_office and three small variants of demo.mps
are used. The work directory, model API and credentials are all temporary.
"""
import argparse
import csv
import gzip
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
    from . import test_office as office
else:
    import test_office as office


PLAIN, PACKED, UPLOADED = 'local-alpha', 'local-beta', 'browser-gamma'
EXTRA = {PLAIN, PACKED, UPLOADED}


def upload(desk, filename, payload, *, expect='added'):
    request = Request(desk.url + '/upload?' + urlencode({'name': filename}), data=payload,
                      headers={'Content-Type': 'application/octet-stream',
                               'X-Local-Token': '' if expect == 'forbidden' else desk.token})
    try:
        response = office.OPENER.open(request, timeout=20)
    except HTTPError as exc:
        response = exc
    with response:
        result = json.load(response)
        if expect == 'forbidden':
            assert response.code == 403 and not result['ok'], result
        elif expect == 'invalid':
            # A syntactically bad HTTP request may fail before per-file validation.
            assert not result.get('added') and (
                (response.code == 200 and result['issues'][0]['reason']) or
                (response.code in (400, 409) and not result['ok'])), (filename, result)
        else:
            assert response.code == 200 and result['ok'] and not result['issues'], result
            assert result['added'] == [expect], result


def indexed_rows(state):
    rows = {r['instance']: r for r in state['rows']}
    assert len(rows) == len(state['rows'])
    assert len({r['id'] for r in state['rows']}) == len(rows)
    return rows


def assert_pairs(state, count):
    for cutoff in ('60', '300'):
        block = state['paired'][cutoff]
        extra, fixed = block['cohorts']['extra'], block['cohorts']['fixed']
        assert extra['planned'] == len(EXTRA) and extra['paired'] == count, extra
        assert fixed['planned'] == len(office.NAMES) and fixed['paired'] == 1, fixed
        assert block['summary']['paired'] == 1 + count


def check_exports(desk, before, expected, count):
    summary, text = desk.get('/summary.json'), desk.get('/pairs.csv')
    exported = json.loads(summary)
    items = {r['instance']: r for r in exported['cases']}
    assert len(items) == len(exported['cases']) == len(before) + len(EXTRA)
    assert_pairs(exported, count)
    extra_csv = [r for r in csv.DictReader(io.StringIO(text)) if r['cohort'] == 'extra']
    assert len(extra_csv) == 2 * len(EXTRA)
    for r in extra_csv:
        assert r['instance'] in EXTRA
        assert r['code'] == exported['paired'][r['seconds']]['rows'][r['instance']]['code']
    for name, frozen in before.items():
        assert items[name] == frozen, name
    for name, payload in expected.items():
        assert not items[name].get('A')
        assert items[name]['source_sha256'] == hashlib.sha256(payload).hexdigest()
    for canary in (office.SECRET, office.HISTORY_ONLY, office.COMMENT, desk.url, 'canonical_model'):
        assert canary not in summary + text
    return items


def exercise(app, api):
    instances = app.parent / 'data/miplib2017/instances'
    with ZipFile(app) as archive:
        demo = archive.read('demo.mps')
    # Distinct costs prove that the parsed model used for each submission is
    # the one stored for that case. The same activation cut remains valid.
    first = demo.replace(b'-6 ', b'-7 ')
    second = gzip.compress(demo.replace(b'-6 ', b'-8 '), mtime=0)
    third = demo.replace(b'-6 ', b'-9 ')
    expected = {PLAIN: first, PACKED: second, UPLOADED: third}
    assert len(set(expected.values()) | {demo}) == 4

    with office.running(app, api, 'append') as desk:
        # Preserve a completed old D alongside the 108 immutable historical C rows.
        desk.start('selected', group='D', names=office.NAMES[:1])
        initial = indexed_rows(desk.idle())
        assert set(initial) == set(office.NAMES) and not any(r['extra'] for r in initial.values())
        assert initial[office.NAMES[0]]['D']['proof'] == 'OPTIMAL'
        old = {r['instance']: r for r in json.loads(desk.get('/summary.json'))['cases']}
        desk.start('selected', 400, group='C', names=office.NAMES[:1])

        # Files can appear after the HTTP service has started, including below
        # subdirectories. Missing, corrupt and ambiguous names must not abort
        # the valid imports in the same request.
        nested = instances / 'another' / 'level'
        nested.mkdir(parents=True)
        (nested / (PLAIN + '.mps')).write_bytes(first)
        (nested / (PACKED + '.mps.gz')).write_bytes(second)
        (instances / 'ambiguous.mps').write_bytes(first)
        (nested / 'ambiguous.mps').write_bytes(third)
        (nested / 'broken.mps').write_bytes(b'bad file')
        (nested / 'continuous.mps').write_bytes(demo.replace(b' BV B         A\n', b''))
        (instances.parent / 'outside.mps').write_bytes(third)
        (nested / 'linked.mps').symlink_to(instances.parent / 'outside.mps')
        available = {c['name'] for c in desk.post('/choices', {})['choices']}
        assert {PLAIN, PACKED} <= available and not available.intersection(office.NAMES)
        assert 'linked' not in available
        desk.post('/add', {'names': [PLAIN]}, 403, authorized=False)
        upload(desk, 'denied.mps', third, expect='forbidden')
        invalid = ['missing', 'ambiguous', 'broken', 'continuous', 'linked',
                   '../outside.mps', office.NAMES[0]]
        result = desk.post('/add', {'names': [PLAIN, *invalid, PACKED + '.mps.gz']})
        assert sorted(result['added']) == [PLAIN, PACKED], result
        assert len(result['issues']) == len(invalid), result
        assert all(issue['name'] and issue['reason'] for issue in result['issues'])
        again = desk.post('/add', {'names': [PLAIN + '.mps', PACKED]})
        assert not again['added'] and len(again['issues']) == 2, again
        for bad in ('../escape.mps', 'payload.txt', PLAIN + '.mps', office.NAMES[0] + '.mps'):
            upload(desk, bad, third, expect='invalid')
        upload(desk, 'corrupt.mps', b'invalid', expect='invalid')
        upload(desk, UPLOADED + '.mps', third, expect=UPLOADED)
        upload(desk, UPLOADED + '.mps', demo, expect='invalid')
        assert not list(app.parent.rglob('escape.mps'))

        state = desk.idle()
        rows = indexed_rows(state)
        assert set(rows) == set(office.NAMES) | EXTRA and len(api.tasks) == 1
        assert {name: row for name, row in rows.items() if not row['extra']} == initial
        assert_pairs(state, 0)
        for name in EXTRA:
            row = rows[name]
            assert row['extra'] and row['ready'] and row['matrix']['n_variables'] == 3, row
            assert all(row[group] is None for group in ('A', 'C', 'D')), row
        check_exports(desk, old, expected, 0)
        assert not EXTRA.intersection(c['name'] for c in desk.post('/choices', {})['choices'])
        previews = [desk.post('/preview', {'group': g, 'instance': UPLOADED}) for g in ('C', 'D')]
        assert previews[0]['task'] == previews[1]['task'] and previews[0]['system'] != previews[1]['system']
        desk.post('/preview', {'group': 'C', 'instance': office.NAMES[0]}, 400)
        desk.start('selected', 400, group='CD', names=[UPLOADED], cohort='fixed')
        desk.start('selected', 400, group='D', names=office.NAMES[:1], cohort='extra')
        assert len(api.tasks) == 1

        # At the first gateway call of a paired request C must be active.
        api.arrived.clear()
        api.release.clear()
        desk.start('selected', group='CD', names=[UPLOADED])
        assert api.arrived.wait(10), api.errors
        active = json.loads(desk.get('/state'))
        assert active['running'] and active['group'] == 'C' and active['active'] == UPLOADED
        desk.post('/add', {'names': [PLAIN]}, 400)
        api.release.set()
        state = desk.idle()
        row = indexed_rows(state)[UPLOADED]
        assert len(api.tasks) == 3 and row['A'] is None, row
        assert all(row[g]['proof'] == 'OPTIMAL' for g in ('C', 'D')), row
        assert api.tasks[1] == api.tasks[2] == previews[0]['task']
        details = desk.post('/detail', {'instance': UPLOADED})
        for field, preview in zip(('C_trials', 'D'), previews):
            calls = details[field][0]['calls']
            assert len(calls) == 2 and json.loads(calls[0]['input'])[0]['content'] == preview['system']
            assert office.COMMENT in calls[-1]['output']
        assert_pairs(state, 1)
        for g in ('C', 'D'):
            assert str(state['paired']['300']['rows'][UPLOADED][g]['objective']) == '-5'
        desk.start('selected', 400, group='CD', names=[UPLOADED])
        desk.start('selected', group='C', names=[PACKED])
        state = desk.idle()
        row = indexed_rows(state)[PACKED]
        assert row['C']['proof'] == 'OPTIMAL' and row['D'] is None, row
        assert_pairs(state, 1)
        snapshot = check_exports(desk, old, expected, 1)
        # Verify that the saved batch uses its own validated copies. Alter only
        # synthetic sources in the disposable input tree, never the saved files.
        (nested / (PLAIN + '.mps')).write_bytes(demo)
        (nested / (PACKED + '.mps.gz')).unlink()

    # The uploaded file and partially completed pair must survive a restart.
    with office.running(app, api, 'append') as desk:
        state = desk.idle()
        assert_pairs(state, 1)
        assert check_exports(desk, old, expected, 1) == snapshot
        assert len(api.tasks) == 4
        desk.start('selected', group='CD', names=[UPLOADED, PACKED], cohort='extra')
        state = desk.idle()
        assert_pairs(state, 2)
        assert len(api.tasks) == 5
        assert all(str(state['paired']['300']['rows'][PACKED][g]['objective']) == '-4'
                   for g in ('C', 'D'))
        desk.start('selected', group='D', names=[PLAIN])
        state = desk.idle()
        assert_pairs(state, 2)
        row = indexed_rows(state)[PLAIN]
        assert row['C'] is None and row['D']['proof'] == 'OPTIMAL', row
        desk.start('selected', group='C', names=[PLAIN])
        state = desk.idle()
        assert_pairs(state, 3)
        assert len(api.tasks) == 7 and not api.errors
        assert all(str(state['paired']['300']['rows'][PLAIN][g]['objective']) == '-3'
                   for g in ('C', 'D'))
        check_exports(desk, old, expected, 3)
        assert (instances / (office.NAMES[0] + '.mps')).read_bytes() == demo

    # Uploading is an offline operation even on a fresh batch without an API profile.
    with office.running(app, api, 'empty') as desk:
        assert not desk.idle()['extra_count']
        upload(desk, 'standalone.mps.gz', second, expect='standalone')
    with office.running(app, api, 'empty') as desk:
        state = desk.idle()
        assert state['extra_count'] == 1 and not state['locked'] and len(api.tasks) == 7
        assert indexed_rows(state)['standalone']['ready']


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
    print('PASS · Manual add, upload, fixed cohort isolation, C/D pairs, restart and exports')


if __name__ == '__main__':
    main()
