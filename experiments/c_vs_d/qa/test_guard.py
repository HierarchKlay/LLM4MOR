"""Offline D guard diagnostics for archived submissions. No model or solver calls.

python3 -B qa/test_guard.py path/to/workbench.pyz --kit ~/Work/tools/mipcp-linux-x64
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch
from zipfile import ZipFile


OLD = 'Use only declarative linear constraints. No files, output, search directives or user functions.'
V2_SHA = '5a690c8a3c76b068940ed19909fc5688e46060f8abf5132555784a3aa1231839'
MARKER = 'unpublished-candidate-fragment'


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def archive(root, case, policy, canonical, attempts):
    base = root / 'D' / case['instance']
    run = base / '20260101-000000-mock'
    llm = run / 'input/llm'
    llm.mkdir(parents=True)
    (llm / 'baseline.mzn').write_text(canonical)
    record = dict(instance=case['instance'], group='D', valid=False, source_sha256=case['source_sha256'],
                  dzn_sha256=case['dzn_sha256'], protocol=dict(policy, context='matched'),
                  candidate_generation_seconds=1., attempts=[])
    for i, (source, reason) in enumerate(attempts, 1):
        folder = llm / f'attempt-{i:03d}'
        folder.mkdir()
        if source is not None:
            (folder / 'candidate.mzn').write_text(source)
            (run / 'input/model.mzn').write_text(source)
        trial = dict(attempt=i, status='ERROR', valid=False, verification='NO_SOLUTION',
                     failure_reason=reason, diagnostic=reason)
        record['attempts'].append(trial)
        write(run / f'trial-{i}/trial.json', trial)
    write(run / 'report.json', record)
    write(base / 'current.json', dict(record, directory=run.name, submission=1))
    return llm


def exercise(work, service):
    root = work / 'mip-rewrite-runs/cd-v2'
    policy = dict(service.POLICY, adapter='C-D-2.0', prompt_sha256=V2_SHA)
    write(root / 'campaign.json', dict(model='mock-model', wire='chat', policy=policy,
                                      context='matched', service_fingerprint='0' * 64))
    canonical = (work / 'canonical/model.mzn').read_text()
    start = canonical.index('var int: objective')
    prefix = canonical[:start] + f'% output {MARKER}\n/* trace\n   assert */\nint: output_count = 0;\n'
    a = prefix + '  predicate p(int: j) = j > 0;\n' + canonical[start:]
    b = prefix + '\n    function int: f(int: i) = i;\n' + canonical[start:]
    line = prefix.count('\n') + 1
    expected = [dict(keyword='predicate', line=line, column=3),
                dict(keyword='function', line=line + 1, column=5)]

    cases = service.CASES[:4]
    names = [c['instance'] for c in cases]
    archive(root, cases[0], policy, canonical, [(a, OLD), (b, OLD)])
    # The current model is from round two. Never attribute it to a missing round one.
    other = 'MiniZinc compilation failed'
    archive(root, cases[1], policy, canonical, [(None, OLD), (b, other)])
    # A file that only contains comments and longer identifiers must not produce a hit.
    archive(root, cases[2], policy, canonical, [(prefix + canonical[start:], OLD)])
    llm = archive(root, cases[3], policy, canonical, [(None, OLD)])
    external = work / 'unrelated.mzn'
    external.write_text(a)
    (llm / 'attempt-001/candidate.mzn').symlink_to(external)

    def snapshot():
        return {p: p.read_bytes() for p in root.rglob('*') if not p.is_symlink() and p.is_file()}

    before = snapshot()
    original_open = Path.open

    def checked_open(path, *args, **kwargs):
        assert path.resolve() != external, 'Opened a candidate outside the submission'
        return original_open(path, *args, **kwargs)

    with patch.object(Path, 'open', checked_open):
        desk = service.Desk(root, work / 'data/miplib2017')
        state = desk.state()
        rows = [row['D'] for row in state['rows'][:4]]
        trials = [desk.detail(dict(instance=name))['D'] for name in names]
        reasons = [t['reason'] for t in trials[0]]
        for message, issue in zip(reasons, expected, strict=True):
            assert issue['keyword'] in message and re.search(rf"第\s*{issue['line']}\s*行", message), message
        assert rows[0]['guard_issue'] == expected[-1] and rows[0]['reason'] == reasons[-1]
        assert [t['guard_issue'] for t in trials[0]] == expected
        assert [t['reason'] for t in trials[1]] == [OLD, other]
        assert [row['reason'] for row in rows[1:]] == [other, OLD, OLD]
        assert not any(row.get('guard_issue') for row in rows[1:])
        assert all(not row['valid'] and row['status'] == 'ERROR' for row in rows)
        for block in state['paired'].values():
            assert all(block['rows'][name]['code'] == 'failed' for name in names)
        assert MARKER not in json.dumps(state)
        exported = desk.summary()
        assert exported['protocol']['prompt_sha256'] == V2_SHA
        assert MARKER not in json.dumps(exported)
        # Keep archived IDs. Previews always describe the next request, even in resumed campaigns.
        preview = desk.preview(dict(instance=names[0]))['system']
        assert hashlib.sha256(preview.encode()).hexdigest() == exported['next_d_protocol']['prompt_sha256'] != V2_SHA
        assert 'local MiniZinc predicate and function' in preview
        fresh = root.parent / 'fresh'
        fresh.mkdir()
        new = service.Desk(fresh, work / 'data/miplib2017').preview(dict(instance=names[0]))['system']
        assert hashlib.sha256(new.encode()).hexdigest() == service.POLICY['prompt_sha256'] != V2_SHA
    assert snapshot() == before, 'Historical files changed'


def main():
    from test_office import fixture
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', type=Path)
    parser.add_argument('--kit', required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        app = fixture(work, args.app.resolve(), args.kit.resolve())
        with ZipFile(app) as src:
            src.extractall(work / 'app')
        sys.path.insert(0, str(work / 'app'))
        import service
        exercise(work, service)
    print('PASS · archived D reasons, per-attempt coordinates, missing files, symlinks and read-only scoring')


if __name__ == '__main__':
    main()
