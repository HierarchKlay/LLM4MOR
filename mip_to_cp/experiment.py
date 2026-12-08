"""Compare the original MIP, the direct CP translation and a CP reformulation."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import time
from fractions import Fraction
from pathlib import Path

from llm_client import LLMRequestError
from .audit import audit
from .checker import check_original, write_miplib_solution
from .generate import generate, validate_candidate
from .lookup import lookup
from .mip_baseline import solve_mip
from .mps import read_mps, UnsupportedModel
from .runner import solve


def save_json(path, data):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    temp.replace(path)


def fresh_directory(path):
    # A run owns its output. Never mix artifacts from overlapping attempts or jobs.
    path.mkdir(parents=True, exist_ok=False)


def _hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def verify_run(run, model, source, directory, checker, native=False):
    """Consume the large vector, leave an original-column SOL and a compact result."""
    values = run.pop('values', None)
    run.update(verification='NO_SOLUTION', original_objective=None, original_bound=None,
               verification_method='exact_mps_and_official_checker' if checker else 'exact_mps_rows')
    bound = run.get('bound')
    if bound is not None:
        run['original_bound'] = str(Fraction(str(bound)) / (1 if native else model.objective_scale))
    if values is None or run['status'] not in ('FEASIBLE', 'OPTIMAL'):
        return
    started = time.monotonic()
    try:
        if native:
            if set(values) != set(model.names):
                raise ValueError('HiGHS column names disagree with the original MPS')
            vector = [round(values[key]) for key in model.names]
            if any(abs(values[key] - val) > 1e-5 for key, val in zip(model.names, vector)):
                raise ValueError('Nonintegral HiGHS incumbent')
        else:
            vector = values
        objective = model.verify(vector)
        if native:
            agrees = math.isclose(float(objective), run['objective'], rel_tol=1e-10, abs_tol=1e-6)
        else:
            agrees = objective * model.objective_scale == run['objective']
        if not agrees:
            raise ValueError(f"Mapped objective {objective} disagrees with solver output {run['objective']}")
        solution = directory / 'original.sol'
        write_miplib_solution(solution, model.names, vector, objective)
        run.update(original_objective=str(objective), solution=solution.name)
        if checker:
            checked = check_original(checker, source, solution, directory)
            run['official_checker'] = {key: checked[key] for key in ('accepted', 'diagnostic', 'returncode')}
            if not checked['accepted']:
                raise ValueError('Official MIPLIB checker did not accept this assignment; see checker.log')
        run['verification'] = 'PASS'
    except (ValueError, OSError) as exc:
        run.update(verification='FAIL', verification_error=str(exc))
    run['verification_seconds'] = round(time.monotonic() - started, 6)


def compare(candidate, baselines, sense):
    """Detect contradictions between verified incumbents and solver optimality claims."""
    def better(x, y):
        return x < y if sense == 'min' else x > y

    def bound_conflicts(bound_run, feasible_run):
        bound = bound_run.get('original_bound')
        if (bound is None or bound_run['status'] not in ('OPTIMAL', 'FEASIBLE', 'UNKNOWN') or
                feasible_run['verification'] != 'PASS'):
            return False
        incumbent = Fraction(feasible_run['original_objective'])
        bound = Fraction(bound)
        tolerance = max(Fraction(1, 1000000), abs(incumbent) / 1000000)
        return better(incumbent, bound) and abs(incumbent - bound) > tolerance

    for name, base in baselines.items():
        if bound_conflicts(candidate, base):
            return f'Candidate objective bound excludes a verified feasible solution from {name}'
        if bound_conflicts(base, candidate):
            return f'{name} objective bound excludes the candidate verified solution'
        if base['status'] == 'INFEASIBLE' and candidate['verification'] == 'PASS':
            return f'{name} reports infeasible but the candidate has a verified feasible solution'
        if base['verification'] != 'PASS':
            continue
        if candidate['status'] == 'INFEASIBLE':
            return f'{name} has a verified feasible solution but the candidate reports infeasible'
        if candidate['verification'] != 'PASS':
            continue
        x, y = Fraction(candidate['original_objective']), Fraction(base['original_objective'])
        if base['status'] == 'OPTIMAL' and better(x, y):
            return f'Candidate improves upon the proven objective from {name}'
        if candidate['status'] == 'OPTIMAL' and better(y, x):
            return f'Candidate optimum is worse than a verified feasible solution from {name}'
    return None


def experiment(source: Path, output: Path, options, *, evidence: dict, client=None, reference=None):
    started = time.monotonic()
    fresh_directory(output)
    groups = {}
    report = dict(instance=source.name.removesuffix('.gz').removesuffix('.mps'),
                  source=str(source), source_sha256=_hash(source), groups=groups,
                  evidence=[{'source': k, 'available_chars': len(v),
                             'available_sha256': hashlib.sha256(v.encode()).hexdigest()}
                            for k, v in evidence.items()],
                  input_mode='reference_allowed' if options.allow_reference_mzn else 'blind',
                  workers=options.workers, limit_seconds=options.seconds)
    def finish(status):
        report.update(status=status, elapsed_seconds=round(time.monotonic() - started, 6))
        save_json(output / 'report.json', report)
        return report

    try:
        model = read_mps(source)
    except UnsupportedModel as exc:
        report['diagnostic'] = str(exc)
        return finish('UNSUPPORTED')
    report['matrix'] = model.describe()
    report['read_seconds'] = round(time.monotonic() - started, 6)
    parameters = dict(minizinc=options.minizinc, solver='cp-sat', seconds=options.seconds, workers=options.workers)
    if not options.no_native:
        native = output / 'A-native'
        native.mkdir()
        run = solve_mip(source, native, seconds=options.seconds, workers=options.workers)
        run['solve_seconds'] = run['seconds']
        verify_run(run, model, source, native, options.checker, native=True)
        groups['A'] = run

    linear = output / 'B-linear'
    begin = time.monotonic()
    model.write_linear(linear)
    report['translation_seconds'] = round(time.monotonic() - begin, 6)
    baseline = solve(linear, **parameters)
    verify_run(baseline, model, source, linear, options.checker)
    disagreement = compare(baseline, groups, model.sense)
    if disagreement:
        baseline['contradiction'] = disagreement
    groups['B'] = baseline

    if client is not None or options.candidate:
        candidate_start = time.monotonic()
        target = output / 'C-structured'
        target.mkdir()
        for filename in ('model.mzn', 'instance.dzn'):
            shutil.copyfile(linear / filename, target / filename)
        feedback = None
        attempts = []
        for number in range(1, (options.repairs if client else 0) + 2):
            begin = time.monotonic()
            run = {'status': 'ERROR', 'verification': 'NO_SOLUTION', 'diagnostic': '', 'original_objective': None}
            try:
                if client is not None:
                    metadata = generate(target, client=client, summary=report['matrix'], evidence=evidence,
                                        feedback=feedback, lookup=lambda query: lookup(model, query))
                else:
                    candidate = validate_candidate(json.loads(options.candidate.read_text(encoding='utf-8')),
                                                   sense=model.sense)
                    (target / 'model.mzn').write_text(candidate['model'], encoding='utf-8')
                    metadata = {key: candidate[key] for key in ('kind', 'justification')}
                generation = round(time.monotonic() - begin, 6)
                # Keep each solver transcript and assignment with the exact model used.
                trial = target / f'run-{number:03d}'
                trial.mkdir()
                shutil.copyfile(target / 'model.mzn', trial / 'model.mzn')
                shutil.copyfile(target / 'instance.dzn', trial / 'instance.dzn')
                run = solve(trial, **parameters)
                run.update(metadata, generation_seconds=generation, directory=str(trial.relative_to(output)),
                           model_changed=_hash(trial / 'model.mzn') != _hash(linear / 'model.mzn'))
                verify_run(run, model, source, trial, options.checker)
                conflict = compare(run, groups, model.sense)
                if conflict:
                    run['contradiction'] = conflict
                if options.audit_limit and run['status'] != 'ERROR' and not conflict and run['verification'] != 'FAIL':
                    run['audit'] = audit(model, trial, kind=metadata['kind'], limit=options.audit_limit, **parameters)
                failed_audit = run.get('audit', {}).get('status') == 'FAIL'
                if conflict or failed_audit or run['verification'] == 'FAIL' or run['status'] == 'ERROR':
                    feedback = (conflict or run.get('verification_error') or
                                (run.get('audit', {}).get('diagnostic') if failed_audit else None)
                                or run.get('diagnostic') or 'Candidate failed validation')
                else:
                    feedback = None
            except (OSError, ValueError, LLMRequestError) as exc:
                run.update(diagnostic=str(exc), generation_seconds=round(time.monotonic() - begin, 6))
                feedback = str(exc)
            attempts.append(run)
            if not feedback:
                break
        report['candidate_source'] = 'live_llm' if client is not None else 'supplied_candidate'
        report['llm_model'] = getattr(client, 'model', None)
        report['attempts'] = attempts
        for attempt in attempts:
            if 'original_bound' in attempt:
                attempt['bound_scope'] = 'candidate_model_in_original_units'
        groups['C'] = attempts[-1]
        report['candidate_generation_seconds'] = round(sum(r.get('generation_seconds', 0) for r in attempts), 6)
        report['candidate_total_seconds'] = round(time.monotonic() - candidate_start, 6)

    # Reference objectives are deliberately read outside the generation/repair loop.
    if reference is not None:
        from .reference import compare_reference
        report['reference'] = reference
        for run in groups.values():
            run['reference_comparison'] = compare_reference(run, reference, model.sense)
    for run in groups.values():
        if (run['verification'] == 'FAIL' or run.get('contradiction') or
            run.get('audit', {}).get('status') == 'FAIL' or
            run.get('reference_comparison', {}).get('status') == 'CONTRADICTION'):
            return finish('VALIDATION_FAILED')
    if any(r['status'] == 'ERROR' for r in groups.values()):
        return finish('ERROR')
    if any(r['status'] == 'UNAVAILABLE' for r in groups.values()):
        return finish('PARTIAL')
    return finish('COMPLETED')
