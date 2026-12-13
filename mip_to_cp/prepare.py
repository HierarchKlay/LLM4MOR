"""Check a local MIPLIB collection and unpack only the inputs used by MIP → CP."""

import os
import shutil
import stat
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from .catalog import catalog_rows


def instance_name(path):
    name = path.name
    for suffix in ('.gz', '.mps'):
        if name.lower().endswith(suffix):
            name = name[:-len(suffix)]
    return name


def preferred_models(data: Path) -> Path:
    """Prefer extracted models, unless the folder is missing or empty."""
    folder = data / 'models'
    archive = data / 'models.zip'
    if archive.is_file() and (not folder.is_dir() or not any(folder.iterdir())):
        return archive
    return folder


def _check(path):
    if path.is_symlink():
        raise ValueError(f'不支持符号链接，请使用本地文件或目录 {path}')
    return path


def _members(archive, select):
    """Build the per-instance lookup before writing anything. Never use ZIP paths as destinations."""
    found = {}
    for item in archive.infolist():
        if item.is_dir():
            continue
        raw = item.filename
        path = PurePosixPath(raw)
        if (path.is_absolute() or '..' in path.parts or '\\' in raw or ':' in raw
                or stat.S_ISLNK(item.external_attr >> 16)):
            raise ValueError(f'无效的 ZIP 条目 {raw}')
        key = select(path)
        if key is not None:
            if key in found:
                raise ValueError(f'{archive.filename} 中存在重名条目 {key}')
            found[key] = item
    return found


def _copy(archive, item, dest):
    """Compare existing files byte for byte. Publish a new file only after ZIP CRC validation."""
    if _check(dest).exists():
        if dest.is_file() and dest.stat().st_size == item.file_size:
            with archive.open(item) as src, dest.open('rb') as old:
                if all(old.read(len(block)) == block for block in iter(lambda: src.read(1 << 20), b'')):
                    return
        raise ValueError(f'已有文件内容不同，已保留原文件，请检查 {dest}')
    dest.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(item) as src, NamedTemporaryFile(dir=dest.parent) as tmp:
        shutil.copyfileobj(src, tmp, 1 << 20)
        tmp.flush()
        os.link(tmp.name, dest)


def prepare(data: Path):
    data = _check(data).resolve()
    print(f'MIPLIB 目录 {data}')
    index = _check(data / 'index')
    csv = _check(index / 'MIPLIB2017_index.csv')
    bundle = _check(data / 'MIPLIB2017_offline_index.zip')
    if not csv.is_file() and bundle.is_file():
        ref = _check(index / 'official') / 'miplib2017-v38.solu'
        targets = {csv.name: csv, ref.name: ref}
        with ZipFile(bundle) as archive:
            items = _members(archive, lambda p: p.name if p.name in targets else None)
            if csv.name not in items:
                raise ValueError(f'{bundle.name} 中缺少 {csv.name}')
            # Validate the catalog before making it visible to the dashboard.
            catalog_rows(bundle, 'collection')
            for key, item in items.items():
                _copy(archive, item, targets[key])
    if not csv.is_file():
        raise ValueError(f'缺少 index/{csv.name}，请放入 {bundle.name} 或已解压的索引')

    rows = catalog_rows(csv, 'collection')
    wanted = {row['instance'] for row in rows}
    benchmark = {row['instance'] for row in rows if row['benchmark']}

    def select(path):
        if path.name.lower().endswith(('.mps', '.mps.gz')):
            name = instance_name(path)
            if name in wanted:
                return name

    instances = _check(data / 'instances')
    local = {}
    for path in instances.rglob('*'):
        name = select(path)
        if _check(path).is_file() and name is not None:
            if name in local:
                raise ValueError(f'本地算例重名，请只保留一份 {name} 的 MPS')
            local[name] = path
    collection = _check(data / 'collection.zip')
    if collection.is_file():
        with ZipFile(collection) as archive:
            items = _members(archive, select)
            for name, item in items.items():
                dest = local.get(name, instances / PurePosixPath(item.filename).name)
                _copy(archive, item, dest)
                local[name] = dest

    print(f'纯整数 MPS 可用数量  Benchmark {len(benchmark & local.keys())}/{len(benchmark)}'
          f'  Collection {len(local)}/{len(wanted)}')
    _check(data / 'models')
    _check(data / 'models.zip')
    models = preferred_models(data)
    if models.is_dir():
        print('附加资料使用 models/ 目录。')
    elif models.name == 'models.zip':
        print('附加资料按需读取 models.zip，无需解压。')
    else:
        print('可选的 models/ 和 models.zip 均未找到，仍可使用 MPS 和索引中的描述。')
    if not local:
        raise ValueError('未找到匹配的纯整数 MPS，请放入 collection.zip 或把算例放到 instances/ 下')
    if len(local) < len(wanted):
        print(f'缺少 {len(wanted) - len(local)} 例，可以先测试已就绪的子集。')
    return 0
