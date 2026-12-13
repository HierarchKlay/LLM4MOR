"""Build an offline installer or a code-only update from the current Git commit."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
# Explicit paths exclude Mac environments, Git credentials and all local run history.
SOURCES = ('LICENSE', 'README.md', 'backends', 'docs', 'example/mip_to_cp', 'llm_client.py',
           'mip_to_cp', 'prompt_loader.py', 'prompts', 'solution_protocol.py', 'scripts', 'tests')
INDEX_FILES = ('MIPLIB2017_index.csv', 'official/miplib2017-v38.solu')


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def build(output, runtime=None, index=None):
    revision = git('rev-parse', 'HEAD').decode().strip()
    if git('status', '--porcelain', '--', *SOURCES):
        print('注意：仅打包已提交的 HEAD，未提交的文件和本地改动不会带入。')
    manifest = dict(revision=revision, timestamp=int(git('show', '-s', '--format=%ct', revision)),
                    sha256={})
    output = Path(output).resolve()
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        target = Path(tmp) / output.name
        with ZipFile(target, 'w') as archive:
            def add(name, data):
                archive.writestr(name, data)
                manifest['sha256'][name] = hashlib.sha256(data).hexdigest()

            add('__main__.py', git('show', revision + ':scripts/usb_install.py'))
            add('app.tar.gz', git('archive', '--format=tar.gz', revision, '--', *SOURCES))
            if runtime:
                add('runtime.tar.xz', runtime.read_bytes())
            if index:
                with ZipFile(index) as source:
                    for name in INDEX_FILES:
                        add('index/' + name, source.read(name))
            archive.writestr('manifest.json', json.dumps(manifest, indent=2))
        target.replace(output)
    print(f'Git {revision[:12]} · {output} · {output.stat().st_size / 1048576:.2f} MiB')
    print('SHA-256', hashlib.sha256(output.read_bytes()).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, help='prepared Linux runtime.tar.xz for a full install')
    parser.add_argument('--index', type=Path, help='optional MIPLIB2017_offline_index.zip')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    build(args.output or ('mipcp-ubuntu.pyz' if args.runtime else 'mipcp-update.pyz'),
          args.runtime, args.index)
