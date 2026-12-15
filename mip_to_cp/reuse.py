"""Opt-in A/B reuse from one explicit run. Never supply archive text to the LLM."""
from __future__ import annotations

from fractions import Fraction
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .performance import annotate_performance
from .prepare import instance_name
from .protocol import file_hash
from .runner import _configuration, _driver_version


class _Miss(ValueError):
    pass


def _require(test, reason):
    if not test:
        raise _Miss(reason)


def _file(root, name):
    path = root / name
    _require(not path.is_symlink() and path.is_file(), '缺少历史文件或文件为链接')
    return path


def _previous(root, report):
    instance = report['instance']
    _require(not root.is_symlink() and root.is_dir(), '历史目录不可用')
    case = root / instance if (root / 'batch.json').is_file() else root
    _require(not case.is_symlink() and case.is_dir() and case.resolve().is_relative_to(root.resolve()),
             '所选批次中没有此算例')
    path = _file(case, 'report.json' if (case / 'report.json').exists() else 'baselines.json')
    prev = json.loads(path.read_bytes())
    # Earlier reports sometimes retained uppercase .MPS or .GZ extensions.
    _require((prev['instance'] == instance or instance_name(Path(prev['instance'])) == instance)
             and prev['source_sha256'] == report['source_sha256'],
             '实例名或原始 MPS 哈希不同')
    old, new = prev['protocol'], report['protocol']
    for field, title in (('version', '实验协议版本'), ('clock', '计时口径'), ('seconds', '时限'),
                         ('workers', '求解线程数'), ('seed', '随机种子'), ('environment', '运行环境'),
                         ('relative_gap_limit', '相对间隙'), ('absolute_gap_limit', '绝对间隙')):
        _require(old[field] == new[field], title + '不匹配')
    for field, title in (('detailed_logs', '日志级别'), ('pin_cores', '绑核模式')):
        _require(old.get(field, False) == new.get(field, False), title + '不匹配')
    if new.get('pin_cores'):
        _require(old.get('assigned_cpus') == new['assigned_cpus'] and old['jobs'] == new['jobs'],
                 '绑核或并行数不匹配')
    return case, prev


def _solver_matches(key, group, prev, report, options, model, folder, target):
    proto = report['protocol']
    applied = group['applied_options']
    worker_key = 'threads' if key == 'A' else 'num_workers'
    _require(applied[worker_key] == proto['workers'] and applied['random_seed'] == proto['seed'],
             '历史求解参数不匹配')
    _require(not (group['status'] == 'OPTIMAL' and proto['relative_gap_limit'] > 0)
             and (not group.get('gap_termination') or (proto['relative_gap_limit'] > 0
                                                       and group['status'] == 'FEASIBLE')),
             '历史证优口径与间隙设置不匹配')
    if key == 'A':
        import highspy
        _require(group['backend'] == 'HiGHS' and group['version'] == highspy.Highs().version(),
                 'HiGHS 版本不匹配')
        _require(applied['mip_rel_gap'] == proto['relative_gap_limit']
                 and applied['mip_abs_gap'] == 0, 'HiGHS 间隙设置不匹配')
        if proto.get('detailed_logs'):
            _require(applied.get('log_dev_level') == 3 and applied.get('mip_report_level') == 2
                     and applied.get('mip_min_logging_interval') == 1, 'HiGHS 日志选项不匹配')
        return
    _require(prev['protocol']['linear_backend'] == proto['linear_backend'], 'B 组求解入口不同')
    _require(applied['relative_gap_limit'] == proto['relative_gap_limit']
             and applied['absolute_gap_limit'] == 0, 'CP-SAT 间隙设置不匹配')
    _require(applied.get('log_subsolver_statistics', False) == proto.get('detailed_logs', False),
             'CP-SAT 日志选项不匹配')
    from .runner import _check_workers
    _check_workers(group, proto['workers'])
    _require(group.get('backend_num_workers', proto['workers']) == proto['workers'],
             '历史 CP-SAT 实际线程数不同')
    if options.linear_backend != 'ortools' and 2 <= proto['workers'] <= 7:
        _require('backend_num_workers' in group or 'log_search_progress' in applied,
                 '无法确认旧 MiniZinc 的实际线程数')
    if options.linear_backend == 'ortools':
        import ortools
        _require(group['numeric_mode'] == 'ortools_mip_scaling' and group['version'] == ortools.__version__
                 and group['model_sense'] == model.sense and group['model_columns'] == len(model.names),
                 'OR-Tools 原生入口或版本不匹配')
        return
    _require(applied['cp_search'] == prev['protocol']['cp_search'] == options.cp_search and
             applied['time_limit_ms'] == math.ceil(options.seconds * 1000), 'B 组搜索或时限不匹配')
    _require(prev['dzn_sha256'] == report['dzn_sha256'] == file_hash(_file(folder, 'instance.dzn'))
             and group['model_sha256'] == file_hash(target / 'model.mzn') == file_hash(_file(folder, 'model.mzn')),
             '规范模型或 DZN 已改变')
    binary = shutil.which(options.minizinc) or os.fspath(options.minizinc)
    config = _configuration(binary, 'cp-sat', 10)
    _require(group['solver_id'] == config['id'] and group['solver_version']
             and group['solver_version'] == config.get('version') and group['minizinc_version']
             and group['minizinc_version'] == _driver_version(binary, 1),
             'MiniZinc 或 CP-SAT 版本不匹配')


def _assignment(folder, model, native):
    # Our writer emits all columns, including zeros, in the original MPS order.
    vector = []
    with _file(folder, 'original.sol').open(encoding='utf-8') as stream:
        _require(stream.readline().startswith('=obj= '), '历史解缺少目标')
        for name in model.names:
            column, value = stream.readline().split()
            _require(column == name, '历史解的原变量顺序不一致')
            value = Fraction(value)
            _require(value.denominator == 1, '历史解包含非整数')
            vector.append(value.numerator)
        _require(not stream.read(1), '历史解包含多余数据')
    return dict(zip(model.names, vector)) if native else vector


def _restore(group, key, folder, target, source, options, model, verify):
    native = key == 'A' or options.linear_backend == 'ortools'
    _require(group['status'] in ('OPTIMAL', 'FEASIBLE', 'UNKNOWN', 'INFEASIBLE')
             and not group.get('contradiction') and not group.get('verification_error')
             and group.get('reference_comparison', {}).get('status') != 'CONTRADICTION',
             '历史状态无效或含矛盾')
    _require(type(group['seconds']) in (int, float) and math.isfinite(group['seconds'])
             and group['seconds'] > 0, '历史计时无效')
    has_solution = group['status'] in ('OPTIMAL', 'FEASIBLE')
    required = 'PASS' if has_solution else 'NO_SOLUTION'
    _require(group['verification'] == required and
             group.get('official_checker', {}).get('accepted', True), '历史解未通过回验')
    original = group['original_objective']
    for field in ('official_checker', 'verification_seconds', 'reference_comparison',
                  'performance', 'solution', 'values'):
        group.pop(field, None)
    with tempfile.TemporaryDirectory(dir=target) as stage:
        temp = Path(stage)
        if has_solution:
            group['values'] = _assignment(folder, model, native)
        verify(group, model, source, temp, options.checker, native=native)
        _require(group['verification'] == required and group['original_objective'] == original,
                 '历史解未通过本次回验')
        if has_solution:
            _require(file_hash(temp / 'original.sol') == file_hash(_file(folder, 'original.sol')),
                     '历史解文件与本次原模型不一致')
        # Recompute requested checkpoints from the original events, including solver timeouts.
        annotate_performance(group, objective_scale=1 if native else model.objective_scale,
                             limit_seconds=options.seconds, checkpoints=options.checkpoints, sense=model.sense)
        logs = ('highs.log',) if key == 'A' else ('solver.stderr', 'solver.log', 'solver.jsonl')
        for name in logs:
            if (folder / name).exists():
                shutil.copyfile(_file(folder, name), temp / name)
        if getattr(options, 'detailed_logs', False):
            _require((temp / ('highs.log' if key == 'A' else 'solver.log')).is_file(), '缺少详细日志')
        if key == 'B':
            if not native and (options.matrix_context in ('fzn', 'both') or (folder / 'model.fzn').exists()):
                shutil.copyfile(_file(folder, 'model.fzn'), temp / 'model.fzn')
                _require(file_hash(temp / 'model.fzn') == group['fzn_sha256'], '历史 FZN 已改变')
        for artifact in temp.iterdir():
            artifact.replace(target / artifact.name)


def reuse_baseline(key, report, source, target, model, options, verify, stage):
    """On a miss, run the ordinary solver for this group, leaving the other group independent."""
    root = getattr(options, 'reuse_from', None)
    if not root:
        return None
    root = Path(root)
    run_id = root.resolve().name
    info = report.setdefault('baseline_reuse', dict(run_id=run_id, misses={}))
    try:
        case, prev = _previous(root, report)
        _require(key in prev['groups'], '历史记录缺少该组')
        group = prev['groups'][key]
        # Reject nonfinite counters or malformed text before any artifact is copied.
        json.dumps(group, ensure_ascii=False, allow_nan=False).encode('utf-8')
        folder = case / target.name
        _require(not folder.is_symlink() and folder.is_dir(), '缺少历史组目录')
        _solver_matches(key, group, prev, report, options, model, folder, target)
        prior = group.get('reused_from') or {}
        origin = prior.get('run_id', run_id)
        jobs = prior.get('jobs', prev['protocol'].get('jobs', 1))
        _require(isinstance(origin, str) and type(jobs) is int and jobs > 0, '历史来源标记无效')
        _restore(group, key, folder, target, source, options, model, verify)
        group['reused_from'] = dict(run_id=origin, via=run_id, instance=report['instance'], jobs=jobs,
                                    different_jobs=jobs != report['protocol']['jobs'])
        stage(f'{key} · 复用历史基线，保留原求解时间 {group["seconds"]:.3f} s')
        return group
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, ImportError,
            ArithmeticError, RuntimeError, subprocess.SubprocessError) as exc:
        # Never expose old archive data, paths or solver diagnostics in the new progress log.
        reason = str(exc) if isinstance(exc, _Miss) else '历史数据不完整或无法核验'
        info['misses'][key] = reason
        stage(f'{key} · {reason}，重新求解')
        return None
