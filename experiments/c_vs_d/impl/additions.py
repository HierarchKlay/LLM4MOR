"""Read-only data discovery and atomic, per-campaign copies of manual inputs."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from zipfile import BadZipFile
import csv

from mip_to_cp.catalog import catalog_rows
from mip_to_cp.mps import read_mps
from mip_to_cp.protocol import file_hash

SUFFIX = re.compile(r'\.mps(?:\.gz)?$', re.I)
# The name is a single, displayable filename stem, never a client-provided path.
def stem(raw, require_file=False):
    if not isinstance(raw, str):
        raise ValueError('请填写算例名称')
    raw = raw.strip()
    if require_file and not SUFFIX.search(raw):
        raise ValueError('文件仅支持 .mps 或 .mps.gz')
    name = SUFFIX.sub('', raw)
    if (not re.fullmatch(r'[\w][\w .+-]*', name) or name.endswith(('.', ' ')) or
            len(name.encode()) > 220):
        raise ValueError('请使用算例名或文件名，不能含路径、控制字符或特殊标点')
    if 'cryptanalysis' in name.casefold():
        raise ValueError('该算例不属于工作台支持的测试范围')
    return name


def discover(data):
    """Allow only regular files under instances. Never resolve a submitted path."""
    root = data/'instances'
    paths = {}
    if not root.is_dir() or root.is_symlink():
        return paths
    for p in root.rglob('*'):
        if not SUFFIX.search(p.name) or p.is_symlink() or not p.is_file() or p.resolve()!=p:
            continue
        try:
            name = stem(p.name, True)
        except ValueError:
            continue
        paths.setdefault(name, []).append(p)
    return paths


def catalog(index):
    if not index:
        return {}
    try:
        return {r['instance']:r for r in catalog_rows(index,'collection')}
    except (OSError, ValueError, KeyError, BadZipFile, csv.Error):
        # A broken optional catalog must not prevent loading user-supplied matrices.
        return {}


def validate(source):
    """Perform the potentially large conversion in a short-lived process, without a solver."""
    model=read_mps(source)
    info=model.describe()
    keys=('sense','n_variables','n_binary','n_constraints','n_nonzeros',
          'derived_bound_count','objective_scale','objective_nonzeros')
    with tempfile.TemporaryDirectory(dir=source.parent) as tmp:
        model.write_linear(Path(tmp))
        fingerprint=file_hash(Path(tmp)/'instance.dzn')
    return dict(matrix={k:info[k] for k in keys if k in info},
                source_sha256=file_hash(source),dzn_sha256=fingerprint)


def entry_path(root):
    target=root/'added'
    if target.is_symlink():
        raise ValueError('附加算例目录不能是符号链接')
    return target


def restore(root, fixed_names):
    folder=entry_path(root)
    if not folder.is_dir():
        return []
    names={n.casefold() for n in fixed_names}
    items=[]
    for path in sorted(folder.iterdir()):
        if path.name.startswith('.') or not path.is_dir() or path.is_symlink():
            continue
        meta=path/'case.json'
        if not meta.is_file() or meta.is_symlink():
            continue
        c=json.loads(meta.read_text(encoding='utf8'))
        name=c['instance']
        if (name!=path.name or stem(name+'.mps',True)!=name or name.casefold() in names or
                c.get('extra') is not True or not re.fullmatch(r'add_[0-9]{4,}',c.get('id','')) or 'C' in c or 'A' in c or 'D' in c
                or c.get('file') not in ('input.mps','input.mps.gz')
                or any(not re.fullmatch('[0-9a-f]{64}',c.get(k,'')) for k in ('source_sha256','dzn_sha256'))):
            raise ValueError('附加算例元数据冲突，请检查 '+path.name)
        names.add(name.casefold())
        source=path/c['file']
        valid=source.is_file() and not source.is_symlink() and file_hash(source)==c['source_sha256']
        items.append((c,source if valid else None))
    return sorted(items,key=lambda x:x[0]['id'])


def add_one(root, raw, paths, known, rows, number, env, upload=None):
    """Accept an instance only after its canonical DZN can be prepared losslessly."""
    name=stem(raw, upload is not None)
    if name.casefold() in known:
        raise ValueError('同名算例已存在，保留原记录。不同模型请使用不同文件名。')
    if upload is not None:
        src=upload
        compressed=raw.lower().endswith('.gz')
    else:
        candidates=paths.get(name,[])
        if SUFFIX.search(raw):
            candidates=[p for p in candidates if p.name.casefold()==raw.casefold()]
        if not candidates:
            raise ValueError('在 instances 目录未找到，请核对名称、大小写，或直接选文件')
        if len(candidates)>1 and len({file_hash(p) for p in candidates})!=1:
            raise ValueError('存在多个同名原件，请直接选择目标文件')
        src=candidates[0]
        compressed=src.suffix.lower()=='.gz'
    target=entry_path(root)
    target.mkdir(exist_ok=True)
    final=target/name
    if final.exists() or final.is_symlink():
        raise ValueError('本批次已有同名目录，未覆盖')
    with tempfile.TemporaryDirectory(prefix='.validating-',dir=target) as tmp:
        path=Path(tmp)
        source=path/('input.mps.gz' if compressed else 'input.mps')
        shutil.copyfile(src,source)
        run=subprocess.run([sys.executable,'-EsB',str(Path(__file__).resolve()),str(source)],
                           env=env,capture_output=True,text=True,stdin=subprocess.DEVNULL)
        if run.returncode or not run.stdout:
            raise ValueError('输入校验进程异常退出，请检查内存、文件格式及大小')
        parsed=json.loads(run.stdout)
        if 'error' in parsed:
            raise ValueError(parsed['error'])
        row=rows.get(name) if upload is None else None
        case=dict(parsed,instance=name,id=f'add_{number:04d}',extra=True,file=source.name,
                  indexed=bool(row),tier=row['tier'] if row else 'P4',
                  subtier=row['subtier'] if row else 'P4',origin='upload' if upload else 'instances')
        (path/'case.json').write_text(json.dumps(case,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        # stage and final reside on the same filesystem. No partial case is visible.
        path.rename(final)
    return case,final/source.name


if __name__=='__main__':
    try:
        print(json.dumps(validate(Path(sys.argv[1])), allow_nan=False))
    except Exception as exc:
        reason=str(exc)[:340] or type(exc).__name__
        if 'continuous variable' in reason:
            reason='含连续变量，本轮仅接受纯整数模型。'+reason
        print(json.dumps({'error':reason}))
