"""Command line entry point for pure-integer MIP to CP experiments."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path
from zipfile import BadZipFile

from llm_client import LLMClient
from .attachments import archive_evidence
from .catalog import catalog_rows, load_evidence
from .experiment import experiment, fresh_directory, save_json
from .reference import read_references


def interface():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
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
    for sub in (catalog, batch):
        sub.add_argument('--scope', choices=['benchmark', 'collection'], default='benchmark')
        sub.add_argument('--limit', type=int, help='first N cases in priority order')
    for sub in (run, batch):
        sub.add_argument('--output', type=Path, required=True, help='new run directory')
        sub.add_argument('--models-zip', type=Path, help='original local MIPLIB models.zip, matched by index')
        sub.add_argument('--allow-reference-mzn', action='store_true', help='explicit expert-model-assisted run')
        sub.add_argument('--solu', type=Path, help='MIPLIB reference objectives, for evaluation only')
        sub.add_argument('--checker', default=os.environ.get('MIPLIB_SOLCHECKER'), help='MIPLIB solchecker executable')
        sub.add_argument('--minizinc', default=os.environ.get('LLM4MOR_MINIZINC', 'minizinc'))
        sub.add_argument('--seconds', type=float, default=60, help='time per solver run and separate audit budget')
        sub.add_argument('--workers', type=int, default=1)
        sub.add_argument('--no-native', action='store_true', help='omit the original HiGHS baseline')
        group = sub.add_mutually_exclusive_group()
        if sub is run:
            group.add_argument('--candidate', type=Path, help='supplied JSON {kind, justification, model}')
        group.add_argument('--live', action='store_true', help='request group C from the configured LLM')
        sub.add_argument('--base-url', default=os.environ.get('LLM_BASE_URL'))
        sub.add_argument('--llm-model', default=os.environ.get('LLM_MODEL'))
        sub.add_argument('--wire-api', choices=('chat', 'responses'), default='chat')
        sub.add_argument('--llm-timeout', type=float, default=180)
        sub.add_argument('--repairs', type=int, default=1, help='maximum additional generations on failure')
        sub.add_argument('--audit-limit', type=int, default=0, help='enumerate original integer box if size <= N')
    return parser


def instance_name(path):
    name = path.name
    for suffix in ('.gz', '.mps'):
        if name.lower().endswith(suffix):
            name = name[:-len(suffix)]
    return name


def inputs(row, files, args):
    evidence = {}
    if row and row['description']:
        evidence['catalog-description'] = row['description']
    evidence.update(load_evidence(files, allow_reference_mzn=args.allow_reference_mzn))
    if row and args.models_zip:
        evidence.update(archive_evidence(args.models_zip, row, allow_reference_mzn=args.allow_reference_mzn))
    return evidence


def summary(row, report):
    result = {'instance': row['instance'], 'tier': row['tier'], 'status': report['status']}
    result['input_mode'] = report['input_mode']
    result['available_sources'] = [e['source'] for e in report['evidence']]
    for group, run in report['groups'].items():
        result[group] = {k: run.get(k) for k in ('status', 'verification', 'original_objective', 'original_bound',
                                                  'seconds', 'solve_seconds', 'flatten_seconds', 'generation_seconds', 'kind') if k in run}
    if 'C' in result:
        result['candidate_total_seconds'] = report['candidate_total_seconds']
        b, c = result['B'], result['C']
        if (report['status'] == 'COMPLETED' and b['status'] == c['status'] == 'OPTIMAL'
                and b['verification'] == c['verification'] == 'PASS'
                and b['original_objective'] == c['original_objective'] and c['seconds'] > 0):
            result['B_over_C_wall_time'] = b['seconds'] / c['seconds']
    return result


def write_batch(output, results, scope):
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
    save_json(output / 'batch.json', {'scope': scope, 'outcomes': dict(cases), 'by_claim': kinds, 'cases': results})


def execute(args):
    if args.command in ('catalog', 'batch'):
        if args.limit is not None and args.limit < 1:
            raise ValueError('--limit must be positive')
        rows = catalog_rows(args.index, args.scope)[:args.limit]
        if args.command == 'catalog':
            for row in rows:
                print(json.dumps(row, ensure_ascii=False))
            return 0
    if (args.workers < 1 or not math.isfinite(args.seconds) or args.seconds <= 0 or args.repairs < 0
            or args.audit_limit < 0 or not math.isfinite(args.llm_timeout) or args.llm_timeout <= 0):
        raise ValueError('Invalid worker count, time limit, audit limit or repair count')
    if args.models_zip and (not args.index or not args.models_zip.is_file()):
        raise ValueError('--models-zip needs an existing models.zip and an index')
    client = None
    if args.live:
        if not args.llm_model or not args.base_url:
            raise ValueError('--live needs --llm-model and --base-url (or LLM_MODEL and LLM_BASE_URL)')
        client = LLMClient(args.base_url, os.environ.get('LLM_API_KEY') or os.environ.get('OPENAI_API_KEY'),
                           args.llm_model, timeout=args.llm_timeout, wire_api=args.wire_api)
    references = read_references(args.solu) if args.solu else {}
    if args.command == 'run':
        name = instance_name(args.mps)
        row = None
        if args.index:
            row = next((r for r in catalog_rows(args.index, 'collection') if r['instance'] == name), None)
            if not row:
                raise ValueError(f'{name} is absent from the selected pure-integer index')
        evidence = inputs(row, args.evidence, args)
        report = experiment(args.mps, args.output, args, evidence=evidence, client=client, reference=references.get(name))
        print(f"{name}: {report['status']}  {args.output / 'report.json'}")
        return int(report['status'] in ('ERROR', 'VALIDATION_FAILED', 'PARTIAL'))

    args.candidate = None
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
    fresh_directory(args.output)
    results = []
    for row in rows:
        name = row['instance']
        record = {'instance': name, 'tier': row['tier']}
        try:
            if Path(name).name != name or name in ('.', '..'):
                raise ValueError('Invalid instance name in catalog')
            if name not in paths:
                record.update(status='MISSING_INPUT')
            else:
                files = []
                if args.evidence_dir:
                    files = sorted(p for p in (args.evidence_dir / name).rglob('*') if p.is_file())
                evidence = inputs(row, files, args)
                report = experiment(paths[name], args.output / name, args, evidence=evidence, client=client,
                                    reference=references.get(name))
                record = summary(row, report)
        except (ValueError, OSError, BadZipFile) as exc:
            record.update(status='ERROR', diagnostic=str(exc))
        results.append(record)
        write_batch(args.output, results, args.scope)
        print(f"{name}: {record['status']}", flush=True)
    return int(any(r['status'] in ('ERROR', 'VALIDATION_FAILED', 'PARTIAL', 'MISSING_INPUT') for r in results))


def main():
    args = interface().parse_args()
    try:
        return execute(args)
    except (ValueError, OSError, BadZipFile) as exc:
        print(f'mip_to_cp: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
