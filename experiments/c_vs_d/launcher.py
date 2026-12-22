"""Ephemeral program extraction. Use the existing private Ubuntu runtime only."""
import argparse,sys,os,tempfile,zipfile,subprocess,platform
from pathlib import Path
p=argparse.ArgumentParser(add_help=False)
p.add_argument('--work',type=Path,default=Path.home()/'Work')
opt,_=p.parse_known_args()
work=opt.work.expanduser().resolve()
kit=work/'tools'/'mipcp-linux-x64'
if sys.platform!='linux' or platform.machine()!='x86_64':
    sys.exit('请在上轮运行实验的 x86_64 Ubuntu 工作机启动。')
py=kit/'python/bin/python3'
mz=kit/'minizinc/bin/minizinc'
check=kit/'checker/solchecker'
for f in (py,mz,check):
    if not f.is_file() or not os.access(f,os.X_OK):
        sys.exit(f'找不到原运行环境 {f}。非默认安装可加 --work 工作目录（含 tools 和 data）。')
env=dict(os.environ,MIPLIB_SOLCHECKER=str(check),MIPCP_MINIZINC=str(mz),
         MZN_STDLIB_DIR=str(kit/'minizinc/share/minizinc'),OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
os.umask(0o077)
with tempfile.TemporaryDirectory(prefix='mip-d-') as tmp,zipfile.ZipFile(sys.argv[0]) as z:
    z.extractall(tmp)
    proc=subprocess.Popen([str(py),'-EsB',str(Path(tmp)/'service.py'),*sys.argv[1:]],env=env)
    try: rc=proc.wait()
    except KeyboardInterrupt:
        try: rc=proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            rc=proc.wait()
    raise SystemExit(rc)
