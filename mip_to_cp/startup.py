"""Shared offline self-check and optional demo for the Mac and Ubuntu launchers."""

import argparse
import json
import os
from pathlib import Path
import platform
import tempfile

from .__main__ import execute, interface
from .catalog import TOY_INDEX


def _choice(output, groups, options, *, checker):
    args = interface().parse_args([
        'run', 'example/mip_to_cp/choice.mps', '--seconds', '30', '--workers', '1',
        '--output', str(output), *options,
    ])
    code = execute(args)
    report = json.loads((output / 'report.json').read_text(encoding='utf-8'))
    passed = code == 0 and report['status'] == 'COMPLETED'
    for name in groups:
        group = report['groups'].get(name, {})
        result = (group.get('status'), group.get('original_objective'), group.get('verification'))
        accepted = group.get('official_checker', {}).get('accepted')
        print(name, *result, end=f' checker={accepted}\n' if checker else '\n')
        if result != ('OPTIMAL', '5/2', 'PASS') or (checker and accepted is not True):
            print(group.get('verification_error') or group.get('diagnostic') or report.get('diagnostic'))
            passed = False
    if not passed:
        raise SystemExit(f'自检失败，请查看上方 {output.name} 的求解和验解信息。')
    return report['groups']


def doctor(*, checker, native):
    import highspy
    import numpy

    print(f'Python {platform.python_version()} ({platform.machine()}) / '
          f'NumPy {numpy.__version__} / HiGHS {highspy.Highs().version()}')
    print('MiniZinc', os.environ['LLM4MOR_MINIZINC'])
    if not checker:
        print('未配置官方 MIPLIB checker，本次按原始 MPS 精确回验。')
    with tempfile.TemporaryDirectory(prefix='mipcp-check-') as tmp:
        groups = _choice(Path(tmp) / 'choice', 'ABC', [
            '--candidate', 'example/mip_to_cp/optimality_only.json', '--audit-limit', '8',
        ], checker=checker)
        cp = groups['C']
        audit = cp.get('audit', {})
        if audit.get('status') != 'PASS' or audit.get('pruned') != 1:
            raise SystemExit('自检失败，C 组枚举审计结果与预期不符。')
        print(f"{cp['minizinc_version']} / CP-SAT {cp['solver_version']}")
        if native:
            _choice(Path(tmp) / 'native', 'B', ['--no-native', '--linear-backend', 'ortools'],
                    checker=checker)
            print('B · OR-Tools 原生导入 MPS 自检通过，目标值 2.5。')
    print('自检通过，未调用模型 API。')


def demo(system):
    out = Path('runs') / f'{system}-demo-12'
    if out.parent.is_symlink() or out.is_symlink():
        raise SystemExit('试跑目录不能是符号链接。')
    if out.exists():
        if not (out / 'batch.json').is_file():
            raise SystemExit(f'{out} 已存在且缺少批次记录，未覆盖。请备份该目录后重试。')
        print(f'保留已有记录 {out}，跳过重复试跑。')
    else:
        print('开始试跑 12 个合成算例，C 组使用固定模型，不调用 GPT。', flush=True)
        out.parent.mkdir(exist_ok=True)
        # Publish only finished batches so an interrupted launch can be retried.
        with tempfile.TemporaryDirectory(prefix='.demo-', dir=out.parent) as tmp:
            work = Path(tmp) / 'batch'
            code = execute(interface().parse_args([
                'batch', str(TOY_INDEX), str(TOY_INDEX.parent), '--scope', 'collection',
                '--candidate', 'example/mip_to_cp/feasible_set.json', '--audit-limit', '8',
                '--seconds', '30', '--workers', '1', '--output', str(work),
            ]))
            work.rename(out)
        if code:
            print('部分试跑未通过，请在网页查看各算例的诊断。')
    print(f'打开「实验记录 → {out.name} → 性能分析」查看试跑结果。')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('system', choices=('Mac', 'Ubuntu'))
    parser.add_argument('action', nargs='?', choices=('start', 'doctor', 'demo', 'native'), default='start')
    parser.add_argument('--native-b', action='store_true')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('端口范围为 1 至 65535')
    checker = args.system == 'Ubuntu' or bool(os.environ.get('MIPLIB_SOLCHECKER'))
    doctor(checker=checker, native=args.native_b or args.action == 'native')
    if args.action == 'doctor':
        return 0
    if args.action == 'demo':
        demo(args.system)
    from .web import serve
    return serve(port=args.port)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ImportError, OSError, ValueError) as error:
        raise SystemExit(f'启动失败，{error}')
