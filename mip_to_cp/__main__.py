"""Command line entry point for pure-integer MIP to CP experiments."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter
from contextlib import closing
from itertools import combinations
from pathlib import Path
from zipfile import BadZipFile

from llm_client import LLMClient, api_key_for, is_openai_url
from .attachments import archive_evidence, extracted_evidence
from .catalog import TOY_INDEX, catalog_rows, load_evidence, select_rows
from .experiment import experiment, fresh_directory, save_json
from .performance import summarize_performance, summarize_primary
from .prepare import instance_name, prepare
from .reference import read_references


def interface():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    web = commands.add_parser('web', help='serve the local experiment dashboard')
    web.add_argument('--port', type=int, default=8765)
    data = commands.add_parser('prepare', help='check local MIPLIB data and unpack pure-integer MPS files offline')
    data.add_argument('data', type=Path, nargs='?', default=Path('../data/miplib2017'))
    catalog = commands.add_parser('catalog', help='list pure-integer cases in input-priority order (JSONL)')
    catalog.add_argument('index', type=Path)
    run = commands.add_parser('run', help='run A/B and optionally C on one MPS')
    run.add_argument('mps', type=Path)
    run.add_argument('--index', type=Path, help='attach catalog description or source-archive metadata')
    run.add_argument('--evidence', type=Path, nargs='+', action='extend', default=[], metavar='FILE')
    batch = commands.add_parser('batch', help='run a ranked set from a local directory of MPS files')
    batch.add_argument('index', type=Path)
    batch.add_argument('instances', type=Path)
    batch.add_argument('--evidence-dir', type=Path, help='supplemental files under <dir>/<instance>/')
    batch.add_argument('--pin-cores', action='store_true',
                       help='Linux: pin each active case to a disjoint set of physical cores of one type')
    batch.add_argument('--jobs', type=int, default=1,
                       help='simultaneous cases (1–32, default 1). Each solver still uses --workers threads')
    for sub in (catalog, batch):
        sub.add_argument('--scope', choices=['benchmark', 'collection'], default='benchmark')
        sub.add_argument('--tiers', nargs='+', action='extend', metavar='TIER',
                         help='one or more broad or detailed tiers, for example P1 P2a')
        sub.add_argument('--names', nargs='+', action='extend', metavar='INSTANCE',
                         help='ordered selection of instance names within the scope and tiers')
        sub.add_argument('--limit', type=int, help='first N cases in priority order')
    for sub in (run, batch):
        sub.add_argument('--output', type=Path, required=True, help='new run directory')
        models = sub.add_mutually_exclusive_group()
        models.add_argument('--models-dir', type=Path, help='extracted MIPLIB models directory')
        models.add_argument('--models-zip', type=Path, help='original local MIPLIB models.zip, matched by index')
        sub.add_argument('--allow-reference-mzn', action='store_true', help='explicit expert-model-assisted run')
        sub.add_argument('--solu', type=Path, help='MIPLIB reference objectives, for evaluation only')
        sub.add_argument('--checker', default=os.environ.get('MIPLIB_SOLCHECKER'), help='MIPLIB solchecker executable')
        sub.add_argument('--minizinc', default=os.environ.get('LLM4MOR_MINIZINC', 'minizinc'))
        sub.add_argument('--seconds', type=float, default=600, help='wall seconds per solver run and separate audit budget (default: 600)')
        sub.add_argument('--relative-gap', type=float, default=0.0,
                         help='relative tolerance in [0,1), e.g. 0.01 for 1%%. Positive tolerances are exploratory')
        sub.add_argument('--detailed-logs', action='store_true',
                         help='verbose HiGHS developer log and readable CP-SAT logs (extra disk and I/O)')
        sub.add_argument('--workers', type=int, default=1, help='threads requested per solver run')
        sub.add_argument('--seed', type=int, default=0, help='native random seed for each backend')
        sub.add_argument('--cp-search', choices=('free', 'default'), default='free',
                         help='free lets CP-SAT select its search; default leaves the MiniZinc backend policy in place')
        sub.add_argument('--checkpoints', type=float, nargs='+', metavar='SECONDS',
                         help='fixed wall-time cutoffs; the full time limit is always included')
        sub.add_argument('--skip-linear', action='store_true', help='compare A/C without solving diagnostic B')
        sub.add_argument('--linear-backend', choices=('minizinc', 'ortools'), default='minizinc',
                         help='B only: use exact MiniZinc conversion or OR-Tools native MPS import and SAT')
        sub.add_argument('--matrix-context', default='summary', choices=('summary', 'mps', 'fzn', 'both'),
                         help='optionally supplement live structured context with bounded excerpts')
        sub.add_argument('--no-native', action='store_true', help='omit the original HiGHS baseline')
        sub.add_argument('--reuse-from', type=Path, metavar='RUN_DIR',
                         help='reuse compatible A/B results from one previous run or batch, solve other cases normally')
        group = sub.add_mutually_exclusive_group()
        group.add_argument('--candidate', type=Path,
                           help='one fixed JSON {kind, justification, model} for all selected instances')
        group.add_argument('--replay-from', type=Path, metavar='RUN_DIR',
                           help='reuse the frozen candidate from a prior run (batch: previous batch root)')
        group.add_argument('--live', action='store_true', help='request group C from the configured LLM')
        sub.add_argument('--base-url', default=os.environ.get('LLM_BASE_URL'))
        sub.add_argument('--llm-model', default=os.environ.get('LLM_MODEL'))
        sub.add_argument('--wire-api', choices=('chat', 'responses'), default='chat')
        sub.add_argument('--reasoning-effort', choices=('none', 'low', 'medium', 'high', 'xhigh'),
                         help='optional model setting, omitted by default')
        sub.add_argument('--reasoning-summary', action='store_true',
                         help='request a public reasoning summary from a compatible Responses endpoint')
        sub.add_argument('--llm-timeout', type=float, default=180)
        sub.add_argument('--llm-retries', type=int, default=3,
                         help='extra retries per transient API failure (0–10, default 3), independent of --repairs')
        sub.add_argument('--repairs', type=int, default=1, help='maximum additional generations on failure')
        sub.add_argument('--audit-limit', type=int, default=0, help='enumerate original integer box if size <= N')
    return parser


def inputs(row, files, args):
    evidence = {}
    if row and row['description']:
        evidence['catalog-description'] = row['description']
    evidence.update(load_evidence(files, allow_reference_mzn=args.allow_reference_mzn))
    if row and args.models_zip:
        evidence.update(archive_evidence(args.models_zip, row, allow_reference_mzn=args.allow_reference_mzn))
    if row and args.models_dir:
        evidence.update(extracted_evidence(args.models_dir, row, allow_reference_mzn=args.allow_reference_mzn))
    return evidence


def summary(row, report):
    result = {'instance': row['instance'], 'tier': row['tier'], 'status': report['status']}
    result['input_mode'] = report['input_mode']
    result['subtier'] = row.get('subtier', row['tier'])
    if 'primary_comparison' in report:
        result['primary_comparison'] = report['primary_comparison']
    if 'diagnostic' in report:
        result['diagnostic'] = report['diagnostic']
    result['protocol'] = report.get('protocol')
    result['available_sources'] = [e['source'] for e in report['evidence']]
    for field in ('read_seconds', 'translation_seconds', 'candidate_source', 'candidate_total_seconds',
                  'candidate_generation_seconds', 'elapsed_seconds'):
        if field in report:
            result[field] = report[field]
    if 'replay' in report:
        result['prior_generation_seconds'] = report['replay'].get('generation_seconds')
    group_fields = ('status', 'verification', 'original_objective', 'original_bound', 'kind', 'model_changed',
                    'seconds', 'input_seconds', 'read_model_seconds', 'solve_seconds', 'flatten_seconds',
                    'generation_seconds', 'verification_seconds', 'first_solution_seconds', 'performance',
                    'numeric_mode', 'backend', 'solver_status', 'solver_stats', 'attempt',
                    'version', 'solver_version', 'reused_from', 'gap_termination', 'backend_num_workers')
    for group, run in report['groups'].items():
        result[group] = {key: run[key] for key in group_fields if key in run}
    for left, right in combinations(('A', 'B', 'C'), 2):
        a, b = result.get(left, {}), result.get(right, {})
        if not all(r.get('verification') == 'PASS' and r.get('performance', {}).get('checkpoints')
                   and r['performance']['checkpoints'][-1]['proof_status'] == 'OPTIMAL' for r in (a, b)):
            continue
        if a['original_objective'] == b['original_objective'] and b['seconds'] > 0:
            result[f'{left}_over_{right}_wall_time'] = a['seconds'] / b['seconds']
    return result


def write_batch(output, results, scope, checkpoints=None, *, jobs=1, workers=1, selected=None, reuse_from=None):
    cases = Counter(r['status'] for r in results)
    kinds = {}
    for row in results:
        candidate = row.get('C')
        if candidate and candidate.get('kind'):
            counts = kinds.setdefault(candidate['kind'], Counter())
            counts['total'] += 1
            counts['verified_incumbents'] += int(candidate['verification'] == 'PASS')
            counts['validation_failed'] += int(row['status'] == 'VALIDATION_FAILED')
            counts['matched_optimal_pairs'] += int('B_over_C_wall_time' in row)
            counts['matched_A_C_optimal_pairs'] += int('A_over_C_wall_time' in row)
    by_claim = {kind: summarize_performance(
        [r for r in results if r.get('C', {}).get('kind') == kind], checkpoints=checkpoints) for kind in kinds}
    selected = [r.get('instance') for r in results] if selected is None else selected
    save_json(output / 'batch.json', {
        'jobs': jobs, 'effective_jobs': min(jobs, len(selected)), 'workers': workers,
        'planned': len(selected), 'selected_instances': selected,
        'reuse_from': reuse_from.resolve().name if reuse_from else None,
        'solver_outcomes': {g: dict(Counter(r[g]['status'] for r in results if g in r and 'status' in r[g]))
                            for g in ('A', 'B', 'C')},
        'verified_gap_returns': {g: sum(bool(r.get(g, {}).get('gap_termination')) and r[g].get('verification') == 'PASS'
                                         for r in results) for g in ('A', 'B', 'C')},
        'reused_counts': {g: sum('reused_from' in r.get(g, {}) for r in results) for g in ('A', 'B')},
        'scope': scope, 'primary_comparison': summarize_primary(results),
        'outcomes': dict(cases), 'by_claim': kinds,
        'performance': summarize_performance(results, checkpoints=checkpoints),
        'performance_by_claim': by_claim, 'cases': results,
    })


def _batch_case(row, source, args, client, reference):
    """One case owns one output directory. Keep the shared report in the parent."""
    name = row['instance']
    record = {'instance': name, 'tier': row['tier'], 'subtier': row['subtier']}
    try:
        if Path(name).name != name or name in ('.', '..'):
            raise ValueError('Invalid instance name in catalog')
        if source is None:
            record.update(status='MISSING_INPUT')
        else:
            files = []
            if args.evidence_dir:
                files = sorted(p for p in (args.evidence_dir / name).rglob('*') if p.is_file())
            evidence = inputs(row, files, args)
            report = experiment(source, args.output / name, args, evidence=evidence, client=client,
                                reference=reference,
                                replay_dir=args.replay_from / name if args.replay_from else None)
            return summary(row, report)
    except (ValueError, OSError, BadZipFile) as exc:
        record.update(status='ERROR', diagnostic=str(exc))
    return record


def _cases(tasks, jobs, slots=None):
    if jobs == 1 and slots is None:
        for index, task in enumerate(tasks):
            yield index, _batch_case(*task)
    else:
        from .parallel import parallel_cases
        yield from parallel_cases(tasks, jobs, slots=slots)


def execute(args):
    if args.command == 'prepare':
        return prepare(args.data)
    if args.command == 'web':
        if not 1 <= args.port <= 65535:
            raise ValueError('--port must be between 1 and 65535')
        from .web import serve
        return serve(port=args.port)
    if args.command in ('catalog', 'batch'):
        if args.limit is not None and args.limit < 1:
            raise ValueError('--limit must be positive')
        rows = select_rows(args.index, args.scope, tiers=args.tiers, names=args.names, limit=args.limit)
        if args.command == 'batch' and not rows:
            raise ValueError('No eligible cases match the selection')
        if args.command == 'catalog':
            for row in rows:
                print(json.dumps(row, ensure_ascii=False))
            return 0
    if (args.workers < 1 or not math.isfinite(args.seconds) or args.seconds <= 0 or args.repairs < 0
            or args.audit_limit < 0 or not math.isfinite(args.llm_timeout) or args.llm_timeout <= 0):
        raise ValueError('Invalid worker count, time limit, audit limit or repair count')
    if not 0 <= args.relative_gap < 1:
        raise ValueError('--relative-gap must be in [0, 1), e.g. 0.01 for 1%')
    if not 0 <= args.seed <= 2147483647:
        raise ValueError('--seed must be between 0 and 2147483647')
    if not 0 <= args.llm_retries <= 10:
        raise ValueError('--llm-retries must be between 0 and 10')
    if args.command == 'batch' and not 1 <= args.jobs <= 32:
        raise ValueError('--jobs must be between 1 and 32')
    if args.reuse_from:
        if args.reuse_from.resolve() == args.output.resolve():
            raise ValueError('--reuse-from and --output must be different directories')
        if not any((args.reuse_from / f).is_file() for f in ('report.json', 'batch.json', 'baselines.json')):
            raise ValueError('--reuse-from needs a run or batch with report.json, batch.json or baselines.json')
    checkpoints = args.checkpoints
    if checkpoints is None:
        checkpoints = [t for t in (60, 300, 600) if t <= args.seconds]
    if any(not math.isfinite(t) or not 0 < t <= args.seconds for t in checkpoints):
        raise ValueError('--checkpoints must be positive, finite and within --seconds')
    args.checkpoints = sorted(set([*checkpoints, args.seconds]))
    if args.replay_from and not args.replay_from.is_dir():
        raise ValueError('--replay-from needs an existing run or batch directory')
    if args.skip_linear and (args.no_native or not (args.live or args.replay_from or args.candidate)):
        raise ValueError('--skip-linear requires group A and a live, replayed or supplied group C')
    if args.matrix_context != 'summary' and not args.live:
        raise ValueError('--matrix-context requires --live')
    if args.skip_linear and args.linear_backend == 'ortools':
        raise ValueError('--linear-backend ortools requires B')
    if args.matrix_context in ('fzn', 'both') and (args.skip_linear or args.linear_backend != 'minizinc'):
        raise ValueError('FlatZinc context needs the MiniZinc version of B')
    if (args.reasoning_effort or args.reasoning_summary) and not args.live:
        raise ValueError('Reasoning options require --live')
    if args.reasoning_summary and (args.wire_api != 'responses' or args.reasoning_effort == 'none'):
        raise ValueError('A reasoning summary needs Responses and an enabled reasoning mode')
    if args.models_dir and (not args.index or not args.models_dir.is_dir()):
        raise ValueError('--models-dir needs the extracted directory and an index')
    if args.models_zip and (not args.index or not args.models_zip.is_file()):
        raise ValueError('--models-zip needs an existing models.zip and an index')
    client = None
    if args.live:
        if not args.llm_model or not args.base_url:
            raise ValueError('--live needs --llm-model and --base-url (or LLM_MODEL and LLM_BASE_URL)')
        key = api_key_for(args.base_url)
        if is_openai_url(args.base_url) and not key:
            raise ValueError('OpenAI requires an API key. Set OPENAI_API_KEY or enter it in the dashboard.')
        client = LLMClient(args.base_url, key, args.llm_model, timeout=args.llm_timeout, retries=args.llm_retries,
                           wire_api=args.wire_api, json_mode=is_openai_url(args.base_url),
                           reasoning_effort=args.reasoning_effort, reasoning_summary=args.reasoning_summary)
    references = read_references(args.solu) if args.solu else {}
    if args.command == 'run':
        name = instance_name(args.mps)
        row = None
        if args.index:
            row = next((r for r in catalog_rows(args.index, 'collection') if r['instance'] == name), None)
            if not row:
                raise ValueError(f'{name} is absent from the selected pure-integer index')
        evidence = inputs(row, args.evidence, args)
        report = experiment(args.mps, args.output, args, evidence=evidence, client=client,
                            reference=references.get(name), replay_dir=args.replay_from)
        print(f"{name}: {report['status']}  {args.output / 'report.json'}")
        if report.get('diagnostic'):
            print(report['diagnostic'], file=sys.stderr)
        return int(report['status'] in ('ERROR', 'VALIDATION_FAILED', 'PARTIAL'))

    if not args.instances.is_dir():
        raise ValueError(f'MPS directory does not exist: {args.instances}')
    paths = {}
    wanted = {r['instance'] for r in rows}
    for path in args.instances.rglob('*'):
        if path.name.lower().endswith(('.mps', '.mps.gz')):
            name = instance_name(path)
            if name in wanted:
                if name in paths:
                    raise ValueError(f'Multiple MPS files for {name}; select a single instance tree')
                paths[name] = path
    # The toy index is read in full, but never label synthetic results as MIPLIB.
    scope = 'toy' if args.index.resolve() == Path(__file__).resolve().parents[1] / TOY_INDEX else args.scope
    slots = None
    if args.pin_cores:
        from .affinity import cpu_slots
        slots = cpu_slots(min(args.jobs, len(rows)), args.workers)
        print(f'按物理核分配 CPU · {slots}', flush=True)
    fresh_directory(args.output)
    tasks = ((r, paths.get(r['instance']), args, client, references.get(r['instance'])) for r in rows)
    finished = {}
    metadata = dict(jobs=args.jobs, workers=args.workers, selected=[r['instance'] for r in rows],
                    reuse_from=args.reuse_from)
    # Persist the selection even if interrupted while every worker is still running.
    write_batch(args.output, [], scope, args.checkpoints, **metadata)
    if args.jobs > 1:
        print(f'并行批次 · 最多 {min(args.jobs, len(rows))} 个算例同时运行 · 每组 {args.workers} 个线程', flush=True)
    with closing(_cases(tasks, args.jobs, slots)) as cases:
        for index, record in cases:
            finished[index] = record
            # Completion order can differ from the selection, even for a partial report.
            ordered = [finished[i] for i in sorted(finished)]
            write_batch(args.output, ordered, scope, args.checkpoints, **metadata)
            print(f"{record['instance']}: {record['status']}", flush=True)
    return int(any(r['status'] in ('ERROR', 'VALIDATION_FAILED', 'PARTIAL', 'MISSING_INPUT')
                   for r in finished.values()))


def main():
    args = interface().parse_args()
    try:
        return execute(args)
    except KeyboardInterrupt:
        print('mip_to_cp: 实验已中止', file=sys.stderr)
        return 130
    except (ValueError, OSError, BadZipFile) as exc:
        print(f'mip_to_cp: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
