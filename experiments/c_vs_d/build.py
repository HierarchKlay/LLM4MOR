"""Build a standalone, deterministic zipapp from source plus a local history."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent
SRC = ROOT/'impl'
FILTER = 'mip_to_cp/excluded_material.sha256'


def encode(v):
    return (json.dumps(v, ensure_ascii=False, separators=(',', ':'), allow_nan=False)+'\n').encode()


def demo():
    """One synthetic reference, only for running tests without the private archive."""
    import tempfile
    sys.path.insert(0,str(SRC))
    from mip_to_cp.mps import read_mps
    raw = SRC/'demo.mps'
    doc=read_mps(raw)
    with tempfile.TemporaryDirectory() as w:
        doc.write_linear(Path(w))
        digest=hashlib.sha256((Path(w)/'instance.dzn').read_bytes()).hexdigest()
    proof=dict(proof_status='OPTIMAL',incumbent_status='verified',original_objective='-2',
               original_bound='-2',relative_gap=0.,absolute_gap=0.)
    result=dict(status='OPTIMAL',verification='PASS',original_objective='-2',original_bound='-2',
                kind='feasible_set',model_changed=False,seconds=1.,proof_seconds=1.,
                official_checker={'accepted':True},reference_comparison={'status':'MATCH'},
                performance=dict(sense='min',limit_seconds=300,checkpoints=[dict(proof,seconds=t) for t in (60,300)]))
    return [dict(instance='demo',id='synthetic',tier='P4',subtier='P4',
                 source_sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),dzn_sha256=digest,
                 reference=dict(status='opt',objective='-2'),matrix=dict(sense='min',n_variables=3,
                 n_binary=3,n_constraints=3,n_nonzeros=6),A=result,C=result,evidence_count=0)]


def build(args):
    entries={'__main__.py': (ROOT/'launcher.py').read_bytes()}
    for pattern in ('*.py','mip_to_cp/*.py','panel.html','panel.css','panel.js',
                    'mip_prompt.txt','mip_prompt_v2.txt','mip_to_cp/cp_prompt.txt',
                    'demo.mps','linear.msc','LICENSE'):
        for p in SRC.glob(pattern):
            if p.is_symlink():
                raise ValueError('Unexpected source symlink')
            entries[p.relative_to(SRC).as_posix()]=p.read_bytes()
    # Never copy executable files, settings or logs from the input package.
    if args.from_pyz:
        with ZipFile(args.from_pyz) as old:
            for name in ('cases.json','review.json',FILTER):
                if name in old.namelist():
                    entries[name]=old.read(name)
    elif args.demo:
        entries['cases.json']=encode(demo())
    else:
        entries['cases.json']=args.cases.read_bytes()
        if args.review:
            entries['review.json']=args.review.read_bytes()
        if args.exclusions:
            entries[FILTER]=args.exclusions.read_bytes()
    entries.setdefault('review.json',b'{}')
    entries.setdefault(FILTER,b'')
    cases=json.loads(entries['cases.json'])
    review=json.loads(entries['review.json'])
    if not cases or len({r['instance'] for r in cases})!=len(cases):
        raise ValueError('Empty cohort or duplicate instance')
    for row in cases:
        name=row['instance']
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', name):
            raise ValueError('Invalid instance name')
        for field in ('source_sha256','dzn_sha256'):
            if not re.fullmatch('[a-f0-9]{64}',row[field]):
                raise ValueError('Invalid input fingerprint')
        for group in ('A','C'):
            r=row[group]
            pm=r['performance']
            if (pm['limit_seconds']!=300 or [p['seconds'] for p in pm['checkpoints']]!=[60,300]
                    or pm['sense']!=row['matrix']['sense'] or r.get('inherited_from')):
                raise ValueError('Incompatible history')
        if name in review:
            rev=review[name]
            if (rev['source_sha256']!=row['source_sha256'] or
                    hashlib.sha256(rev['model'].encode()).hexdigest()!=rev['sha256']):
                raise ValueError('Review does not match history')
    if set(review)-{r['instance'] for r in cases}:
        raise ValueError('Unexpected review entries')
    for name,content in entries.items():
        if name.endswith('.py'):
            compile(content,name,'exec')
    with ZipFile(args.output,'x') as out:
        for name,content in sorted(entries.items()):
            out.writestr(ZipInfo(name,(2020,1,1,0,0,0)),content,compress_type=ZIP_DEFLATED,compresslevel=9)
    print(f'{len(cases)} cases, {len(review)} reviews, {args.output}  {hashlib.sha256(args.output.read_bytes()).hexdigest()}')


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--from-pyz',type=Path,help='Reuse only local history, reviews and held-out hashes')
    source.add_argument('--cases',type=Path,help='Private, allowlisted case manifest')
    source.add_argument('--demo',action='store_true',help='Use the synthetic fixture')
    parser.add_argument('--review',type=Path)
    parser.add_argument('--exclusions',type=Path)
    parser.add_argument('-o','--output',type=Path,default=Path('llm4mor-cd.pyz'))
    args=parser.parse_args()
    if (args.review or args.exclusions) and not args.cases:
        parser.error('Use --review and --exclusions with --cases')
    build(args)
