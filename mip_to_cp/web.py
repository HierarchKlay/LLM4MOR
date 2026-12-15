"""Loopback dashboard. Launch the same CLI in a separate process for each experiment."""
from __future__ import annotations

from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
import json
import math
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit
from zipfile import BadZipFile

from llm_client import api_key_for, is_openai_url
from .benchmark import PAIRS, compare_batch, select_cases
from .catalog import SUBTIERS, TOY_INDEX, catalog_rows, select_rows
from .connection import diagnose, invalid_settings
from .experiment import save_json
from .parallel import _stop_tree
from .prepare import preferred_models
from .protocol import logical_cpus
from .solver_stats import solver_stats
from .trace import read_trace


_ASSETS = Path(__file__).with_name('web_assets')
_OPENAI = 'https://api.openai.com/v1'
_DEMO = Path('example/mip_to_cp')
_CONTENT_TYPES = {'index.html': 'text/html', 'app.js': 'text/javascript', 'style.css': 'text/css'}
for _asset in ('trace', 'profile', 'diagnostics', 'analysis'):
    _CONTENT_TYPES[_asset + '.js'] = 'text/javascript'
    _CONTENT_TYPES[_asset + '.css'] = 'text/css'
_DEFAULTS = {
    'index': '../data/miplib2017/index/MIPLIB2017_index.csv',
    'instances': '../data/miplib2017/instances',
    'models': '../data/miplib2017/models',
    'solu': '../data/miplib2017/index/official/miplib2017-v38.solu',
}


def _component(value):
    if (not isinstance(value, str) or not value or value.startswith('.')
            or any(c in value for c in ('/', '\\', ':', '\0'))):
        raise ValueError('无效的运行目录名或算例名称')
    return value


def _endpoint(value):
    url = urlsplit(value)
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
            or url.query or url.fragment or any(c.isspace() for c in value)):
        raise ValueError('请输入有效的 HTTP(S) 服务地址，密钥请填在单独的输入框中')
    return value.rstrip('/')


def _string(params, field, default=''):
    value = params.get(field, default)
    if not isinstance(value, str) or any(c in value for c in ('\n', '\r', '\0')):
        raise ValueError(f'{field} 应为单行文字')
    return value.strip()


def _can_pin():
    return sys.platform.startswith('linux') and hasattr(os, 'sched_setaffinity') and hasattr(os, 'sched_getaffinity')


def _reasoning(params):
    effort = _string(params, 'reasoning_effort')
    summary = params.get('reasoning_summary', False)
    if effort not in ('', 'none', 'low', 'medium', 'high', 'xhigh') or type(summary) is not bool:
        raise ValueError('请选择有效的推理设置')
    if summary and (params.get('wire_api') != 'responses' or effort == 'none'):
        raise ValueError('请在 Responses 接口下启用推理，再请求摘要')
    return effort, summary


def _json(path):
    if path.is_symlink():
        raise ValueError('运行记录不可链接到其他文件')
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('运行记录格式不正确')
    return value


def _solver_measures(directory, row, keys):
    """Only expose numerical diagnostics. Never follow a path supplied by a report."""
    groups = {}
    for key in keys:
        run = row.get(key)
        if not run:
            continue
        folder = None
        if key == 'B':
            folder = directory / ('B-native' if run.get('numeric_mode') == 'ortools_mip_scaling' else 'B-linear')
        elif key == 'C' and 'solver_stats' not in run:
            # Older batch summaries omit the final attempt number. Do not assume it was 1.
            attempt = run.get('attempt')
            if attempt is None and (directory / 'report.json').is_file():
                try:
                    report = _json(directory / 'report.json')
                    if report.get('instance') == row['instance']:
                        attempt = report.get('groups', {}).get('C', {}).get('attempt')
                except (OSError, ValueError):
                    pass
            if type(attempt) is int and 1 <= attempt <= 99999999:
                folder = directory / 'C-structured' / f'run-{attempt:03d}'
        values = solver_stats(run, folder)
        timing = {k: run.get(k) for k in ('seconds', 'input_seconds', 'read_model_seconds',
                                          'first_solution_seconds', 'solve_seconds', 'verification_seconds',
                                          'flatten_seconds')}
        if key == 'C':
            timing['candidate_generation_seconds'] = row.get('candidate_generation_seconds')
            timing['candidate_route_seconds'] = row.get('primary_comparison', {}).get('candidate_route_seconds')
        for name, value in timing.items():
            if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                values[name] = value
        groups[key] = values
    origins = {k: (row[k].get('reused_from') or {}) for k in groups}
    return dict(instance=row['instance'], tier=row.get('subtier') or row.get('tier'), groups=groups,
                jobs=(row.get('protocol') or {}).get('jobs', 1),
                origins={k: {f: v.get(f) for f in ('run_id', 'jobs')} for k, v in origins.items() if v})


class Dashboard:
    def __init__(self, repository):
        self.repository = Path(repository).resolve()
        self.workspace = self.repository.parent
        self.runs = self.repository / 'runs'
        self.metadata = self.runs / '.web'
        if self.runs.is_symlink() or self.metadata.is_symlink():
            raise ValueError('请使用仓库内独立的 runs 目录')
        self.metadata.mkdir(exist_ok=True, parents=True)
        self.lock = threading.Lock()
        self.probe_lock = threading.Lock()
        self.job = None

    def _default(self, key):
        if key != 'models':
            return _DEFAULTS[key]
        data = Path(_DEFAULTS[key]).parent
        return str(data / preferred_models(self.repository / data).name)

    def config(self):
        defaults = {key: self._default(key) for key in _DEFAULTS}
        exists = {key: (self.repository / value).exists() for key, value in defaults.items()}
        base = os.environ.get('LLM_BASE_URL', '')
        try:
            base = _endpoint(base)
        except ValueError:
            base = ''
        return {**defaults, 'exists': exists, 'tiers': SUBTIERS, 'base_url': base,
                'native_sat': find_spec('ortools') is not None, 'logical_cpus': logical_cpus(),
                'can_pin_cores': _can_pin(),
                'llm_model': os.environ.get('LLM_MODEL', ''),
                'demo': (self.repository / _DEMO / 'choice.mps').is_file(),
                'toy': (self.repository / TOY_INDEX).is_file() and
                       any((self.runs / name / 'batch.json').is_file()
                           for name in ('Mac-demo-12', 'Ubuntu-demo-12')),
                'openai': {'base_url': _OPENAI, 'model': 'gpt-5.4-mini', 'wire_api': 'responses',
                           'has_api_key': bool(api_key_for(_OPENAI))},
                'has_api_key': bool(base and api_key_for(base))}

    def _demo(self):
        folder = self.repository / _DEMO
        if any(not p.is_file() or p.resolve() != p
               for p in (folder / 'choice.mps', folder / 'problem.txt')):
            raise ValueError('未找到内置 choice 示例，请检查 example/mip_to_cp 目录')
        return folder

    def _path(self, params, key, *, allow_missing=False):
        raw = _string(params, key, self._default(key))
        if not raw:
            raise ValueError(f'请在数据设置中填写 {key} 路径')
        path = (self.repository / raw).resolve()
        if not path.is_relative_to(self.workspace):
            raise ValueError(f'路径须位于工作目录 {self.workspace} 内')
        if not allow_missing and not path.exists():
            raise ValueError(f'未找到 {raw}，请检查数据设置中的 {key} 路径')
        return path

    def _source(self, params, *, listing=False):
        scope = _string(params, 'scope', 'benchmark')
        if scope == 'toy':
            # Ignore any MIPLIB paths in the dashboard's data settings.
            params = {'index': str(TOY_INDEX), 'instances': str(TOY_INDEX.parent)}
            scope = 'collection'
        index = self._path(params, 'index')
        if not (index.is_file() and index.suffix.lower() in ('.csv', '.zip')):
            raise ValueError('请选择 CSV 或 ZIP 格式的 MIPLIB 索引')
        instances = self._path(params, 'instances', allow_missing=listing)
        if listing and not instances.exists():
            return index, instances, {}, scope
        if not instances.is_dir():
            raise ValueError('请选择包含 MPS 的算例目录')
        files = {}
        for file in instances.rglob('*'):
            if file.name.lower().endswith(('.mps', '.mps.gz')) and file.is_file():
                if not file.resolve().is_relative_to(self.workspace):
                    raise ValueError('MPS 文件路径超出工作目录')
                name = file.name[:-7] if file.name.lower().endswith('.gz') else file.name[:-4]
                files.setdefault(name, []).append(file)
        return index, instances, files, scope

    def catalog(self, params):
        if params.get('scope') == 'demo':
            folder = self._demo()
            return {'tiers': SUBTIERS, 'rows': [{
                'instance': 'choice', 'available': True, 'binaries': 3, 'integers': 0,
                'continuous': 0, 'constraints': 1, 'tier': 'demo', 'subtier': '示例',
                'subtier_reason': '仓库自带的功能测试，不计入 MIPLIB',
                'has_description': True, 'source_location': 'example/mip_to_cp/problem.txt',
                'description': (folder / 'problem.txt').read_text(encoding='utf-8').strip(),
            }]}
        index, instances, files, scope = self._source(params, listing=True)
        rows = catalog_rows(index, scope)
        for row in rows:
            row['available'] = len(files.get(row['instance'], ())) == 1
        response = {'rows': rows, 'tiers': SUBTIERS}
        if not instances.is_dir():
            response['warning'] = '已读取索引，请在数据路径中指定本地算例目录'
        return response

    def _run_path(self, run_id):
        path = self.runs / _component(run_id)
        if path.is_symlink():
            raise ValueError('运行目录不可使用符号链接')
        return path

    def _command(self, params, output):
        mode = _string(params, 'mode')
        if mode not in ('baseline', 'live', 'replay'):
            raise ValueError('请选择基线、在线生成或冻结复测')
        names = params.get('names')
        if not isinstance(names, list) or not names or any(not isinstance(n, str) for n in names):
            raise ValueError('请至少选择一个有效算例')
        scope = _string(params, 'scope', 'benchmark')
        demo = scope == 'demo'
        if demo:
            if names != ['choice']:
                raise ValueError('内置示例仅支持 choice')
            folder = self._demo()
            files = {'choice': [folder / 'choice.mps']}
        else:
            index, instances, files, scope = self._source(params)
            rows = select_rows(index, scope, names=names)
            names = [r['instance'] for r in rows]
        for name in names:
            if name.startswith('-'):
                raise ValueError('算例名称不能以连字符开头')
            if len(files.get(name, ())) != 1:
                raise ValueError(f'{name} 的 MPS 文件缺失或有重名')
        replay = None
        if mode == 'replay':
            replay = self._run_path(params.get('replay_from'))
            if not replay.is_dir():
                raise ValueError('未找到上次的运行目录')
        if demo:
            args = ['run', str(_DEMO / 'choice.mps')]
            if mode == 'live':
                args.extend(['--evidence', str(_DEMO / 'problem.txt')])
            if replay and not (replay / 'report.json').is_file():
                raise ValueError('请选择 choice 单例记录进行复测')
        elif replay and (replay / 'report.json').is_file():
            if names != [_json(replay / 'report.json').get('instance')]:
                raise ValueError('单例复测须选择原运行使用的算例')
            args = ['run', str(files[names[0]][0]), '--index', str(index)]
        else:
            args = ['batch', str(index), str(instances), '--scope', scope, '--names', *names]
            if replay:
                for name in names:
                    previous = replay / _component(name)
                    if previous.is_symlink() or not (previous / 'report.json').is_file():
                        raise ValueError(f'冻结目录缺少 {name} 的实验记录')
        jobs = params.get('jobs', 1)
        retries = params.get('llm_retries', 3)
        if type(jobs) is not int or not 1 <= jobs <= 32:
            raise ValueError('并行算例数须为 1 至 32 的整数')
        if type(retries) is not int or not 0 <= retries <= 10:
            raise ValueError('自动重试次数须为 0 至 10 的整数')
        if args[0] == 'batch':
            args.extend(['--jobs', str(jobs)])
        pin = params.get('pin_cores', False)
        if type(pin) is not bool or (pin and (args[0] != 'batch' or not _can_pin())):
            raise ValueError('仅 Linux 批量实验支持绑定物理核')
        if pin:
            args.append('--pin-cores')
        if mode == 'live':
            args.extend(['--llm-retries', str(retries)])
        if replay:
            args.extend(['--replay-from', str(replay)])
        reuse_id = params.get('reuse_from')
        if reuse_id not in ('', None):
            reuse = self._run_path(reuse_id)
            if reuse == output or not any((reuse / f).is_file() and not (reuse / f).is_symlink()
                                          for f in ('report.json', 'batch.json', 'baselines.json')):
                raise ValueError('请选择含有求解结果的历史记录')
            args.extend(['--reuse-from', str(reuse)])
        args.extend(['--output', str(output)])
        for key in (() if demo or params.get('scope') == 'toy' else ('models', 'solu')):
            if key == 'models' and mode != 'live':
                continue
            if not params.get(key, (self.repository / self._default(key)).exists()):
                continue
            path = self._path(params, key)
            if key == 'solu':
                if not path.is_file() or path.suffix.lower() != '.solu':
                    raise ValueError('请选择 .solu 格式的参考文件')
                args.extend(['--solu', str(path)])
            elif path.is_dir():
                args.extend(['--models-dir', str(path)])
            elif path.is_file() and path.suffix.lower() == '.zip':
                args.extend(['--models-zip', str(path)])
            else:
                raise ValueError('请选择模型目录或 models.zip')
        args.extend(self._solver_options(params, mode))
        if pin:
            from .affinity import cpu_slots
            cpu_slots(min(jobs, len(names)), params.get('workers', 1))
        env = self._connection(params, mode)
        if mode == 'live':
            args.extend(['--live', '--wire-api', _string(params, 'wire_api', 'chat'),
                         '--matrix-context', _string(params, 'matrix_context', 'summary')])
            effort, summary = _reasoning(params)
            if effort:
                args.extend(['--reasoning-effort', effort])
            if summary:
                args.append('--reasoning-summary')
        # Preserve the offline launcher's -S/PYTHONPATH or -E/-s environment.
        flags = [flag for enabled, flag in ((sys.flags.no_site, '-S'), (sys.flags.ignore_environment, '-E'),
                                             (sys.flags.no_user_site, '-s')) if enabled]
        return [sys.executable, *flags, '-B', '-u', '-m', 'mip_to_cp', *args], env, len(names)

    @staticmethod
    def _solver_options(params, mode):
        args = []
        skip = params.get('skip_linear', False)
        context = _string(params, 'matrix_context', 'summary')
        if context not in ('summary', 'both', 'mps', 'fzn'):
            raise ValueError('请选择有效的矩阵输入模式')
        if type(skip) is not bool or (skip and (mode == 'baseline' or
                                                mode == 'live' and context in ('fzn', 'both'))):
            raise ValueError('基线或需要 FZN 的实验应启用 B 组')
        if skip:
            args.append('--skip-linear')
        backend = _string(params, 'linear_backend', 'minizinc')
        if backend not in ('minizinc', 'ortools'):
            raise ValueError('请选择有效的 B 组求解入口')
        if backend == 'ortools':
            if skip or mode == 'live' and context in ('fzn', 'both'):
                raise ValueError('原生导入需要启用 B 组，且无法提供 FZN 摘录')
            if find_spec('ortools') is None:
                raise ValueError('当前 Python 环境缺少 ortools。Mac 可运行 bash scripts/mac.sh native')
            args.extend(['--linear-backend', backend])
        cp_search = _string(params, 'cp_search', 'free')
        if cp_search not in ('free', 'default'):
            raise ValueError('请选择有效的搜索模式')
        args.extend(['--cp-search', cp_search])
        gap = params.get('relative_gap', 0)
        if type(gap) not in (float, int) or not 0 <= gap < 1:
            raise ValueError('相对 gap 须大于等于 0 且小于 100%')
        if gap:
            args.extend(['--relative-gap', str(gap)])
        verbose = params.get('detailed_logs', False)
        if type(verbose) is not bool:
            raise ValueError('详细日志设置无效')
        if verbose:
            args.append('--detailed-logs')
        for key, default, minimum in (('seconds', 600, 1), ('workers', 1, 1), ('seed', 0, 0),
                                       ('repairs', 1, 0), ('audit_limit', 0, 0), ('llm_timeout', 180, 1)):
            value = params.get(key, default)
            real = key in ('seconds', 'llm_timeout')
            if (type(value) not in ((float, int) if real else (int,)) or
                    not minimum <= value <= 2147483647):
                raise ValueError(f'{key} 数值超出有效范围')
            args.extend(['--' + key.replace('_', '-'), str(value)])
        cuts = params.get('checkpoints', [])
        if (not isinstance(cuts, list) or
                any(type(x) not in (float, int) or not 0 < x <= params.get('seconds', 600) for x in cuts)):
            raise ValueError('时间截点须为不超过求解时限的正数')
        if cuts:
            args.extend(['--checkpoints', *map(str, cuts)])

        return args

    def _connection(self, params, mode):
        env = os.environ.copy()
        for key in ('LLM_API_KEY', 'OPENAI_API_KEY', 'LLM_BASE_URL', 'LLM_MODEL'):
            env.pop(key, None)
        if mode == 'live':
            defaults = self.config()
            base = _endpoint(_string(params, 'base_url', defaults['base_url']))
            model = _string(params, 'llm_model', defaults['llm_model'])
            wire = _string(params, 'wire_api', 'chat')
            if not model or wire not in ('chat', 'responses'):
                raise ValueError('请填写模型名称并选择有效的接口格式')
            key = _string(params, 'api_key')
            official = is_openai_url(base)
            if not key and (official or base == defaults['base_url']):
                key = api_key_for(base)
            if official and not key:
                raise ValueError('请填写 OpenAI API Key，或在启动前设置 OPENAI_API_KEY')
            env['OPENAI_API_KEY' if official else 'LLM_API_KEY'] = key
            env.update(LLM_BASE_URL=base, LLM_MODEL=model)
        return env

    def test_connection(self, params):
        # Never start an experiment, read a case or persist connection results.
        if not self.probe_lock.acquire(blocking=False):
            return invalid_settings('busy')
        try:
            try:
                env = self._connection(params, 'live')
                effort, summary = _reasoning(params)
            except ValueError:
                defaults = self.config()
                base = params.get('base_url', defaults['base_url'])
                model = params.get('llm_model', defaults['llm_model'])
                if isinstance(base, str) and not base.strip():
                    return invalid_settings('missing_url')
                if isinstance(model, str) and not model.strip():
                    return invalid_settings('missing_model')
                if (isinstance(base, str) and is_openai_url(base.strip())
                        and not params.get('api_key') and not api_key_for(base.strip())):
                    return invalid_settings('missing_key')
                return invalid_settings('settings')
            return diagnose(base=env['LLM_BASE_URL'], model=env['LLM_MODEL'],
                            key=env.get('LLM_API_KEY') or env.get('OPENAI_API_KEY', ''),
                            wire=_string(params, 'wire_api', 'chat'), effort=effort, summary=summary,
                            timeout=params.get('llm_timeout', 180))
        finally:
            self.probe_lock.release()

    def start(self, params):
        run_id = time.strftime('%Y%m%d-%H%M%S-') + secrets.token_hex(3)
        output = self._run_path(run_id)
        command, env, total = self._command(params, output)
        with self.lock:
            if self.job:
                raise ValueError('已有实验正在进行，请等待完成或先停止')
            state = dict(id=run_id, created=time.time(), total=total, status='running',
                         mode=params.get('mode'), completed=0, log='')
            save_json(self.metadata / f'{run_id}.json', state)
            try:
                process = subprocess.Popen(command, cwd=self.repository, env=env, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                                           start_new_session=(os.name == 'posix'))
            except OSError:
                (self.metadata / f'{run_id}.json').unlink(missing_ok=True)
                raise
            self.job = process, state
            secret = env.get('LLM_API_KEY') or env.get('OPENAI_API_KEY')
            self.watcher = threading.Thread(target=self._watch, args=(process, state, secret),
                                            daemon=True)
            self.watcher.start()
        return {'id': run_id}

    def _watch(self, process, state, secret):
        lines = deque(maxlen=100)
        with process.stdout:
            for line in process.stdout:
                if secret:
                    line = line.replace(secret, '***')
                lines.append(line[:2048])
                with self.lock:
                    state['log'] = ''.join(lines)
        code = process.wait()
        with self.lock:
            if state['status'] == 'running':
                state['status'] = 'completed' if code == 0 else 'failed'
            self.job = None
            save_json(self.metadata / (state['id'] + '.json'), state)

    def stop(self, run_id):
        with self.lock:
            if not self.job or self.job[1]['id'] != run_id:
                raise ValueError('该实验已结束或不存在')
            process, state = self.job
            state['status'] = 'stopped'
            _stop_tree(process)
            watcher = self.watcher
        watcher.join(timeout=5)
        return {'id': run_id, 'status': 'stopped'}

    @staticmethod
    def _batch_overview(report):
        """Do not transfer the protocol and per-solver time series for every row."""
        rows = []
        for row in report['cases']:
            fields = ('instance', 'tier', 'subtier', 'candidate_source', 'candidate_generation_seconds',
                      'diagnostic', 'status', 'primary_comparison')
            item = {k: row[k] for k in fields if k in row}
            for name in ('A', 'B', 'C'):
                if name in row:
                    fields = ('status', 'verification', 'original_objective', 'seconds', 'kind',
                              'numeric_mode', 'reused_from', 'gap_termination')
                    item[name] = {k: row[name][k] for k in fields if k in row[name]}
            rows.append(item)
        overview = ('scope', 'outcomes', 'primary_comparison', 'performance', 'jobs', 'effective_jobs',
                    'workers', 'planned', 'reused_counts', 'reuse_from')
        common = ('relative_gap_limit', 'detailed_logs', 'pin_cores')
        protocol = next((r['protocol'] for r in report['cases'] if r.get('protocol')), {})
        return {**{k: report[k] for k in overview if k in report},
                **{k: protocol[k] for k in common if k in protocol},
                'cases': rows, 'compact': True}

    def detail(self, run_id, *, include_report=True, compact=False):
        path = self._run_path(run_id)
        with self.lock:
            state = self.job[1].copy() if self.job and self.job[1]['id'] == run_id else None
        metadata = self.metadata / (run_id + '.json')
        if state is None and metadata.is_file():
            state = _json(metadata)
            if state['status'] == 'running':
                state['status'] = 'stopped'
        batch = path / 'batch.json'
        single = path / 'report.json'
        if batch.is_file():
            report = _json(batch)
            completed = len(report['cases'])
        elif single.is_file():
            report = _json(single)
            completed = 1
        elif state is not None:
            report, completed = None, 0
        else:
            raise FileNotFoundError('找不到该实验记录')
        if state is None:
            failed = report.get('status') in ('ERROR', 'VALIDATION_FAILED', 'PARTIAL')
            failed |= any(report.get('outcomes', {}).get(s) for s in ('ERROR', 'VALIDATION_FAILED', 'PARTIAL', 'MISSING_INPUT'))
            state = dict(id=run_id, created=path.stat().st_mtime, total=completed, log='',
                         status='failed' if failed else 'completed')
            if batch.is_file() and report.get('planned', completed) > completed:
                state.update(status='stopped', total=report['planned'])
        state['completed'] = completed
        if include_report:
            state['report'] = (self._batch_overview(report) if compact and report and 'cases' in report else report)
        else:
            state.pop('log', None)
            state['supports_reuse'] = False
            if state['status'] != 'running':
                if batch.is_file():
                    state['supports_reuse'] = (
                        any(row.get('A') or row.get('B') for row in report['cases'])
                        or any(not f.parent.is_symlink() and not f.is_symlink() and f.is_file()
                               for f in path.glob('*/baselines.json')))
                elif single.is_file():
                    state['supports_reuse'] = any(k in report.get('groups', {}) for k in ('A', 'B'))
                else:
                    checkpoint = path / 'baselines.json'
                    state['supports_reuse'] = checkpoint.is_file() and not checkpoint.is_symlink()
        return state

    def history(self):
        names = {d.name for d in self.runs.iterdir()
                 if not d.name.startswith('.') and d.is_dir() and not d.is_symlink()}
        names.update(f.stem for f in self.metadata.glob('*.json'))
        runs = []
        for name in names:
            try:
                runs.append(self.detail(name, include_report=False))
            except (OSError, KeyError, ValueError):
                continue
        with self.lock:
            active = self.job[1]['id'] if self.job else None
        return {'active': active, 'runs': sorted(runs, key=lambda run: run['created'], reverse=True)}

    def case(self, run_id, name):
        run = self._run_path(run_id)
        if (run / 'report.json').is_file():
            report = _json(run / 'report.json')
            if report.get('instance') != name:
                raise ValueError('该次运行不包含指定算例')
            return report
        directory = run / _component(name)
        if directory.is_symlink():
            raise ValueError('禁止从外部链接读取实验结果')
        return _json(directory / 'report.json')

    def analysis(self, run_id, params, *, diagnostics=False):
        root = self._run_path(run_id)
        batch = _json(root / 'batch.json')
        rows = batch['cases']
        allowed = {'pair', 'tier', 'kind'} if diagnostics else {'pair', 'tier', 'kind', 'clock', 'shift'}
        if set(params) - allowed:
            raise ValueError('无效的分析参数')
        pair = params.get('pair', 'AC')
        if pair not in PAIRS or any(not any(k in r for r in rows) for k in pair):
            raise ValueError('本次实验没有所选的两组记录')
        if not diagnostics:
            return compare_batch(rows, **params)
        records = []
        for row in select_cases(rows, pair, params.get('tier', ''), params.get('kind', '')):
            directory = root / _component(row['instance'])
            if directory.is_symlink():
                raise ValueError('禁止从外部链接读取实验结果')
            records.append(_solver_measures(directory, row, pair))
        return {'keys': list(pair), 'rows': records}

    def case_stats(self, run_id, name):
        root = self._run_path(run_id)
        report = self.case(run_id, name)
        if report.get('instance') != name:
            raise ValueError('实验记录与算例名不符')
        directory = root if (root / 'report.json').is_file() else root / _component(name)
        groups = report.get('groups', {})
        keys = [k for k in 'ACB' if k in groups]
        return {'keys': keys, 'rows': [_solver_measures(directory, {**report, **groups}, keys)]}

    def lessons(self):
        """Read completed cards only on an explicit request from the review tab."""
        cards = []
        for pattern in ('*/lessons/lessons.json', '*/*/lessons/lessons.json'):
            for file in self.runs.glob(pattern):
                try:
                    relative = file.relative_to(self.runs)
                    if relative.parts[0].startswith('.') or file.resolve() != file:
                        continue
                    card = _json(file)
                    if card.get('artifact_type') != 'mipcp_postrun_lessons':
                        continue
                    cards.append({'run_id': relative.parts[0], 'path': relative.as_posix(),
                                  'created': file.stat().st_mtime, 'card': card})
                except (OSError, ValueError, RuntimeError):
                    continue
        return {'artifact_type': 'mipcp_postrun_lessons',
                'items': sorted(cards, key=lambda item: item['created'], reverse=True)}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Request URLs may contain local paths.

    def _send(self, status, result, mime='application/json'):
        body = result if isinstance(result, bytes) else json.dumps(result, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; object-src 'none'; "
                         "base-uri 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(body)

    def _dispatch(self):
        app = self.server.app
        request = urlsplit(self.path)
        path = request.path
        parts = [unquote(s) for s in path.split('/')]
        if self.command == 'POST':
            length = int(self.headers.get('Content-Length', '0'))
            if self.headers.get_content_type() != 'application/json' or length < 0 or length > 256 * 1024:
                raise ValueError('请提交不超过 256 KB 的 JSON')
            body = json.loads(self.rfile.read(length) or b'{}')
            if not isinstance(body, dict):
                raise ValueError('请求须为 JSON 对象')
            if path == '/api/connection-test':
                return self._send(200, app.test_connection(body))
            if path == '/api/runs':
                return self._send(201, app.start(body))
            if len(parts) == 5 and parts[1:3] == ['api', 'runs'] and parts[4] == 'stop':
                return self._send(200, app.stop(parts[3]))
        elif path == '/api/config':
            return self._send(200, app.config())
        elif path == '/api/catalog':
            params = {k: v[0] for k, v in parse_qs(request.query, keep_blank_values=True).items()}
            return self._send(200, app.catalog(params))
        elif path == '/api/runs':
            return self._send(200, app.history())
        elif path == '/api/lessons':
            return self._send(200, app.lessons())
        elif len(parts) == 4 and parts[1:3] == ['api', 'runs']:
            compact = parse_qs(request.query).get('view') == ['summary']
            return self._send(200, app.detail(parts[3], compact=compact))
        elif len(parts) == 5 and parts[1:3] == ['api', 'runs'] and parts[4] in ('analysis', 'stats'):
            params = {k: v[0] for k, v in parse_qs(request.query, keep_blank_values=True).items()}
            return self._send(200, app.analysis(parts[3], params, diagnostics=parts[4] == 'stats'))
        elif len(parts) == 6 and parts[1:3] == ['api', 'runs'] and parts[4] == 'cases':
            return self._send(200, app.case(parts[3], parts[5]))
        elif len(parts) == 7 and parts[1:3] == ['api', 'runs'] and parts[4] == 'cases' and parts[6] == 'stats':
            return self._send(200, app.case_stats(parts[3], parts[5]))
        elif len(parts) == 7 and parts[1:3] == ['api', 'runs'] and parts[4] == 'cases' and parts[6] == 'trace':
            root = app._run_path(parts[3])
            name = _component(parts[5])
            directory = root if (root / 'report.json').is_file() else root / name
            params = {k: v[0] for k, v in parse_qs(request.query, keep_blank_values=True).items()}
            return self._send(200, read_trace(directory, name, params))
        elif path == '/' or (len(parts) == 2 and parts[1] in _CONTENT_TYPES):
            name = parts[1] or 'index.html'
            return self._send(200, (_ASSETS / name).read_bytes(), _CONTENT_TYPES[name])
        self._send(404, {'error': '未找到页面或接口'})

    def do_GET(self):
        host = self.headers.get('Host')
        allowed = {f'{name}:{self.server.server_port}' for name in ('localhost', '127.0.0.1')}
        if self.server.server_port == 80:
            allowed.update(('localhost', '127.0.0.1'))
        external = self.headers.get('Sec-Fetch-Site') not in (None, 'same-origin', 'none')
        opening_page = self.command == 'GET' and self.path in ('/', '/index.html')
        if (host not in allowed or self.headers.get('Origin') not in (None, f'http://{host}')
                or (external and not opening_page)):
            return self._send(403, {'error': '只接受本机同源请求'})
        try:
            self._dispatch()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except FileNotFoundError as exc:
            self._send(404, {'error': str(exc)})
        except (ValueError, OSError, BadZipFile, KeyError, TypeError) as exc:
            self._send(400, {'error': str(exc)})

    do_POST = do_GET


def make_server(port=8765, repository=None):
    app = Dashboard(repository or Path.cwd())
    server = ThreadingHTTPServer(('127.0.0.1', port), _Handler)
    server.app = app
    return server


def serve(port=8765):
    def interrupt(*_):
        raise KeyboardInterrupt

    with make_server(port) as server:
        print(f'打开 http://127.0.0.1:{server.server_port}/ 进入实验台。按 Ctrl+C 退出。', flush=True)
        on_main_thread = threading.current_thread() is threading.main_thread()
        if on_main_thread:
            old_handler = signal.signal(signal.SIGTERM, interrupt)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if on_main_thread:
                signal.signal(signal.SIGTERM, old_handler)
            job = server.app.job
            if job:
                try:
                    server.app.stop(job[1]['id'])
                except ValueError:
                    pass  # The experiment may already have exited.
    return 0
