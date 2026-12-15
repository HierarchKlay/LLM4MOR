"""Inputs, clock policy and provenance for a paired MIP/CP benchmark run."""

import hashlib
import json
import os
from pathlib import Path
import platform


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def logical_cpus():
    return len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else os.cpu_count()


def protocol(options):
    cpu = platform.processor()
    try:
        for line in Path('/proc/cpuinfo').read_text().splitlines():
            if line.partition(':')[0].strip() == 'model name':
                cpu = line.partition(':')[2].strip()
                break
    except OSError:
        pass
    return {
        'version': 4, 'primary_pair': 'A_C',
        'linear_backend': None if options.skip_linear else options.linear_backend,
        'reasoning_effort': options.reasoning_effort, 'reasoning_summary': options.reasoning_summary,
        'linear_baseline': not options.skip_linear, 'max_repairs': options.repairs,
        'matrix_context': options.matrix_context,
        'jobs': getattr(options, 'jobs', 1),
        'llm_retries': getattr(options, 'llm_retries', 3),
        'llm_timeout': getattr(options, 'llm_timeout', 180),
        'clock': 'engine_input_wall',
        'clock_scope': {'A': 'native input preparation, MPS reading and HiGHS.run',
                        'B': ('MPS import and SAT with native OR-Tools scaling'
                              if options.linear_backend == 'ortools' else 'MiniZinc flattening and CP-SAT'),
                        'C': 'MiniZinc invocation including flattening and CP-SAT'},
        'seconds': options.seconds, 'workers': options.workers, 'seed': options.seed,
        'cp_search': options.cp_search, 'checkpoints': options.checkpoints,
        'relative_gap_limit': getattr(options, 'relative_gap', 0.0), 'absolute_gap_limit': 0,
        'detailed_logs': getattr(options, 'detailed_logs', False),
        'pin_cores': getattr(options, 'pin_cores', False),
        'assigned_cpus': getattr(options, 'assigned_cpus', None),
        'environment': {'system': platform.system(), 'release': platform.release(),
                        'arch': platform.machine(), 'processor': cpu or None,
                        'python': platform.python_version(),
                        'available_logical_cpus': logical_cpus()},
    }


def frozen_candidate(root, source_hash, linear):
    """Read the model actually run in C, including pre-protocol run directories."""
    previous = json.loads((root / 'report.json').read_text(encoding='utf-8'))
    if not isinstance(previous, dict) or previous.get('source_sha256') != source_hash:
        raise ValueError('Replay input MPS SHA-256 does not match the previous run')
    groups = previous.get('groups')
    selected = groups.get('C') if isinstance(groups, dict) else None
    directory = selected.get('directory') if isinstance(selected, dict) else None
    if not isinstance(directory, str):
        raise ValueError('Previous report has no archived group C trial')
    trial = (root / directory).resolve()
    if not trial.is_relative_to(root.resolve()):
        raise ValueError('Archived trial is outside the previous run')
    old_model = trial / 'model.mzn'
    model_hash = file_hash(old_model)
    if selected.get('model_sha256', model_hash) != model_hash:
        raise ValueError('Archived model.mzn differs from its recorded SHA-256')
    data_hash = file_hash(trial / 'instance.dzn')
    if previous.get('dzn_sha256', data_hash) != data_hash or data_hash != file_hash(linear / 'instance.dzn'):
        raise ValueError('Replay canonical instance.dzn differs from the archived C input')
    if file_hash(root / 'B-linear' / 'model.mzn') != file_hash(linear / 'model.mzn'):
        raise ValueError('Replay B model differs from the archived baseline')
    prior = previous.get('replay', {})
    if not isinstance(prior, dict):
        raise ValueError('Invalid archived replay metadata')
    provenance = {'directory': str(root), 'model_sha256': model_hash,
                  'input_mode': previous.get('input_mode', 'unknown'),
                  'source': prior.get('source', previous.get('candidate_source')),
                  'generation_evidence': prior.get('generation_evidence', previous.get('evidence', [])),
                  'llm_model': prior.get('llm_model', previous.get('llm_model')),
                  'generation_seconds': prior.get('generation_seconds',
                      previous.get('candidate_generation_seconds') if previous.get('candidate_source') == 'live_llm' else None)}
    candidate = {key: selected.get(key) for key in ('kind', 'justification')}
    if selected.get('mapping'):
        candidate['mapping'] = selected['mapping']
    candidate['model'] = old_model.read_text(encoding='utf-8')
    return candidate, provenance
