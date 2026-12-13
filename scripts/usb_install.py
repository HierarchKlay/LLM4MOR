"""Entry point inside mipcp-ubuntu.pyz and mipcp-update.pyz. Ubuntu stdlib only."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import tempfile
from zipfile import BadZipFile, ZipFile


APP = Path('LLM4MOR')
KIT = Path('tools/mipcp-linux-x64')
MARKER = 'mipcp-release.json'
LAUNCH = APP / 'scripts/ubuntu.sh'
INDEX = Path('data/miplib2017/index')


def checked(archive, manifest, name):
    data = archive.read(name)
    if hashlib.sha256(data).hexdigest() != manifest['sha256'][name]:
        raise ValueError(f'{name} 校验失败，请重新复制离线包。')
    return data


def unpack(payload, target):
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(payload), mode='r|*') as source:
        source.extractall(target, filter='data')


def current(folder):
    if folder.is_symlink() or (folder / MARKER).is_symlink():
        raise ValueError(f'安装目录或版本文件为符号链接，已停止。请检查 {folder}')
    if not folder.exists() or (folder.is_dir() and not any(folder.iterdir())):
        return {}
    if not (folder / MARKER).is_file() or (folder / '.git').exists():
        raise ValueError(f'{folder} 已有其他文件，未覆盖。请先把原目录改名保留。')
    return json.loads((folder / MARKER).read_text(encoding='utf-8'))


def activate(stage, work, paths):
    """Switch on one filesystem. Roll back renames on error, retaining the previous code."""
    moves = []
    backup = None

    def move(src, dst):
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        moves.append((src, dst))

    try:
        for rel in paths:
            dest = work / rel
            if dest.exists():
                if backup is None:
                    backup = Path(tempfile.mkdtemp(prefix='mipcp-backup-', dir=work))
                move(dest, backup / rel)
            move(stage / rel, dest)
            if rel == APP and backup and (backup / APP / 'runs').exists():
                # Move history directly between durable directories, never into scratch.
                move(backup / APP / 'runs', dest / 'runs')
    except BaseException:
        for src, dst in reversed(moves):
            dst.rename(src)
        raise
    if backup:
        print(f'旧版程序已保留在 {backup}，原有 runs 记录由新版继续使用。')


def install(archive, stage, work):
    meta = json.loads(archive.read('manifest.json'))
    checked(archive, meta, '__main__.py')
    revision = meta['revision']
    print(f'LLM4MOR · {revision[:12]} · {work}', flush=True)
    if (work / 'tools').is_symlink() or (work / APP / 'runs').is_symlink():
        raise ValueError('请使用本地 tools 与 runs 目录。')
    previous, runtime = current(work / APP), current(work / KIT)
    if previous.get('timestamp', 0) > meta['timestamp']:
        raise ValueError('已安装的代码更新。请直接运行 bash ~/Work/LLM4MOR/scripts/ubuntu.sh')
    kit_hash = meta['sha256'].get('runtime.tar.xz')
    targets = []
    if kit_hash and kit_hash != runtime.get('sha256'):
        print('正在解压独立 Python、HiGHS、MiniZinc、OR-Tools 和验解器…', flush=True)
        unpack(checked(archive, meta, 'runtime.tar.xz'), stage / KIT)
        (stage / KIT / MARKER).write_text(json.dumps({'sha256': kit_hash}))
        targets.append(KIT)
    elif runtime:
        (stage / 'tools').mkdir()
        (stage / KIT).symlink_to(work / KIT, target_is_directory=True)
    else:
        raise ValueError('首次安装需要 mipcp-ubuntu.pyz，当前包仅含程序更新。')

    # A separate dataset can outlive any release. Never merge indexes implicitly.
    index = work / INDEX
    if ('index/MIPLIB2017_index.csv' in meta['sha256'] and not index.exists()
            and not index.is_symlink() and index.resolve() == index
            and not (index.parent / 'MIPLIB2017_offline_index.zip').exists()):
        for name in ('MIPLIB2017_index.csv', 'official/miplib2017-v38.solu'):
            dest = stage / INDEX / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(checked(archive, meta, 'index/' + name))
        targets.append(INDEX)
    if previous.get('revision') == revision and KIT not in targets:
        activate(stage, work, targets)
        print('已安装当前版本，复用已有程序和实验记录。', flush=True)
        return False
    unpack(checked(archive, meta, 'app.tar.gz'), stage / APP)
    (stage / APP / MARKER).write_text(json.dumps(meta, indent=2))
    targets.append(APP)

    print('在切换版本前验证求解器和原解回验…', flush=True)
    subprocess.run(['/bin/bash', stage / LAUNCH, 'doctor'], check=True)
    activate(stage, work, targets)
    print('安装完成。日常启动请运行 bash ~/Work/LLM4MOR/scripts/ubuntu.sh', flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description='安装或更新本地 MIP → CP 实验台，默认自检后开启网页。')
    parser.add_argument('mode', choices=('doctor', 'web'), nargs='?', default='web')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('端口范围为 1 至 65535')
    if sys.platform != 'linux' or platform.machine() != 'x86_64' or sys.version_info < (3, 12):
        parser.error('请在 x86_64 Ubuntu 上使用系统 Python 3.12 及以上版本运行。')
    import fcntl
    os.umask(0o077)
    work = Path.home().resolve() / 'Work'
    work.mkdir(exist_ok=True)
    work = work.resolve()
    with (work / '.mipcp-install.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('实验台仍在运行，请先在原终端按 Ctrl+C 退出。') from None
        with ZipFile(sys.argv[0]) as archive, tempfile.TemporaryDirectory(dir=work) as tmp:
            tested = install(archive, Path(tmp), work)
    if tested and args.mode == 'doctor':
        return
    options = [] if args.mode == 'web' and not tested else [args.mode]
    if args.mode != 'doctor':
        options += ['--port', str(args.port)]
    os.execv('/bin/bash', ['bash', work / LAUNCH, *options])


if __name__ == '__main__':
    try:
        main()
    except (BadZipFile, KeyError, OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f'离线部署未完成，{exc}') from None
