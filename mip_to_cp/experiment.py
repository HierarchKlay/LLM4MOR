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
from .generate import SYSTEM, generate, matrix_evidence, validate_candidate
from .lessons import archive_lessons
from .lookup import lookup
from .mip_baseline import solve_mip
from .mps import read_mps, UnsupportedModel
from .reuse import reuse_baseline
from .runner import solve
from .performance import annotate_performance, primary_comparison
from .prepare import instance_name
from .protocol import file_hash, frozen_candidate, protocol


def save_json(path, data):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    temp.replace(path)


def fresh_directory(path):
    # A run owns its output. Never mix artifacts from overlapping attempts or jobs.
    path.mkdir(parents=True, exist_ok=False)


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
                raise ValueError('Solver column names disagree with the original MPS')
            vector = [round(values[key]) for key in model.names]
            if any(abs(values[key] - val) > 1e-5 for key, val in zip(model.names, vector)):
                raise ValueError('Nonintegral solver incumbent')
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


def _evidence_metadata(evidence):
    return [{'source': name, 'available_chars': len(text),
             'available_sha256': hashlib.sha256(text.encode()).hexdigest()}
            for name, text in evidence.items()]


def _write_mapping(trial, model, run):
    """Archive the executable MiniZinc projection and its original-column contract."""
    projection = {
        'implementation': 'model.mzn', 'model_sha256': run['model_sha256'],
        'output': 'x', 'index_base': 1, 'original_columns': model.names,
        'objective_scale': model.objective_scale, 'sense': model.sense,
        'kind': run['kind'], 'mapping': run.get('mapping'), 'justification': run['justification'],
    }
    save_json(trial / 'mapping.json', projection)
    run['mapping_file'] = 'mapping.json'


def experiment(source: Path, output: Path, options, *, evidence: dict, client=None, reference=None, replay_dir=None):
    started = time.monotonic()
    fresh_directory(output)
    groups = {}
    report = dict(instance=instance_name(source),
                  source=str(source), source_sha256=file_hash(source), groups=groups,
                  protocol=protocol(options),
                  evidence=_evidence_metadata(evidence),
                  input_mode='reference_allowed' if options.allow_reference_mzn else 'blind',
                  workers=options.workers, limit_seconds=options.seconds)
    report['protocol']['lessons'] = 'post_run_only'
    if client is not None:
        report['protocol']['system_prompt_sha256'] = hashlib.sha256(SYSTEM.encode('utf-8')).hexdigest()
        report['protocol']['wire_api'] = getattr(client, 'wire_api', None)

    snapshot = output / 'baselines.json'

    def checkpoint():
        # Interrupted runs may have valid A/B measurements even before C returns.
        save_json(snapshot, {key: report[key] for key in
                             ('instance', 'source_sha256', 'dzn_sha256', 'protocol', 'groups')
                             if key in report})

    def finish(status):
        report.update(status=status, elapsed_seconds=round(time.monotonic() - started, 6))
        save_json(output / 'report.json', report)
        snapshot.unlink(missing_ok=True)
        # Reporting is a one-way sink. Never send a lesson to this or any later request.
        if 'C' in groups:
            try:
                archive_lessons(report, output)
            except (OSError, ValueError, TypeError) as exc:
                print(f'经验归档失败，实验报告已保留。{exc}', flush=True)
        return report

    def stage(message):
        print(f"{report['instance']} · {message}", flush=True)

    direct = options.linear_backend == 'ortools'
    prepare_cp = not direct or bool(client is not None or options.candidate or replay_dir is not None)
    stage('读取与转换 MPS' if prepare_cp else '读取原始 MPS 以备回验')
    read_start = time.monotonic()
    try:
        model = read_mps(source, prepare_minizinc=prepare_cp)
    except UnsupportedModel as exc:
        report['diagnostic'] = str(exc)
        return finish('UNSUPPORTED')
    report['matrix'] = model.describe()
    report['read_seconds'] = round(time.monotonic() - read_start, 6)
    parameters = dict(minizinc=options.minizinc, solver='cp-sat', seconds=options.seconds, workers=options.workers,
                      seed=options.seed, cp_search=options.cp_search)
    # Keep independent mathematical audits at zero gap even for exploratory solves.
    solver_options = dict(relative_gap=report['protocol']['relative_gap_limit'],
                          detailed_logs=report['protocol']['detailed_logs'])
    linear = output / 'B-linear'
    report['translation_seconds'] = 0.0
    if prepare_cp:
        begin = time.monotonic()
        model.write_linear(linear)
        report['translation_seconds'] = round(time.monotonic() - begin, 6)
        report['dzn_sha256'] = file_hash(linear / 'instance.dzn')
        baseline_model_hash = file_hash(linear / 'model.mzn')
    frozen = None
    if replay_dir is not None:
        try:
            frozen, report['replay'] = frozen_candidate(replay_dir, report['source_sha256'], linear)
            frozen = validate_candidate(frozen, sense=model.sense)
        except (OSError, ValueError) as exc:
            report['diagnostic'] = f'Cannot replay archived candidate: {exc}'
            return finish('ERROR')
        report['input_mode'] = report['replay']['input_mode']
        report['evidence'] = report['replay']['generation_evidence']
    if not options.no_native:
        native = output / 'A-native'
        native.mkdir()
        run = reuse_baseline('A', report, source, native, model, options, verify_run, stage)
        if run is None:
            stage('A · HiGHS 求解')
            run = solve_mip(source, native, seconds=options.seconds, workers=options.workers,
                            seed=options.seed, **solver_options)
            verify_run(run, model, source, native, options.checker, native=True)
        groups['A'] = run
        checkpoint()

    if not options.skip_linear:
        target = output / 'B-native' if direct else linear
        if direct:
            target.mkdir()
        baseline = reuse_baseline('B', report, source, target, model, options, verify_run, stage)
        if baseline is None and direct:
            from .native_sat import solve_native_sat
            stage('B · OR-Tools 直接导入 MPS 并求解')
            baseline = solve_native_sat(source, target, seconds=options.seconds,
                                        workers=options.workers, seed=options.seed, **solver_options)
            baseline['numeric_mode'] = 'ortools_mip_scaling'
            if (baseline.get('model_sense') not in (None, model.sense) or
                    baseline.get('model_columns') not in (None, len(model.names))):
                baseline.update(status='ERROR', diagnostic='OR-Tools imported a different objective sense '
                                'or column count from the original MPS', values=None)
            verify_run(baseline, model, source, target, options.checker, native=True)
        elif baseline is None:
            stage('B · 线性 CP 求解')
            baseline = solve(linear, **parameters, **solver_options)
            baseline['model_sha256'] = baseline_model_hash
            if (linear / 'model.fzn').is_file():
                baseline['fzn_sha256'] = file_hash(linear / 'model.fzn')
            verify_run(baseline, model, source, linear, options.checker)
        disagreement = compare(baseline, groups, model.sense)
        if disagreement:
            baseline['contradiction'] = disagreement
        groups['B'] = baseline
        checkpoint()

    if client is not None and options.matrix_context != 'summary':
        preview_started = time.monotonic()
        extra = matrix_evidence(source, linear, options.matrix_context)
        evidence = {**evidence, **extra}
        report['evidence'] = _evidence_metadata(evidence)
        report['matrix_excerpts'] = list(extra)
        report['excerpt_seconds'] = time.monotonic() - preview_started
        if 'B-linear/model.fzn' in extra:
            report['fzn_preparation_seconds'] = baseline.get('flatten_seconds')

    if client is not None or options.candidate or frozen is not None:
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
            generation = 0.0
            preparing_candidate = True
            try:
                if client is not None:
                    stage(f'C · LLM 第 {number} 轮' + ('修复' if feedback else '重构'))
                    metadata = generate(target, client=client, summary=report['matrix'], evidence=evidence,
                                        feedback=feedback, lookup=lambda query: lookup(model, query))
                    generation = round(time.monotonic() - begin, 6)
                else:
                    candidate = frozen if frozen is not None else validate_candidate(
                        json.loads(options.candidate.read_text(encoding='utf-8')), sense=model.sense)
                    (target / 'model.mzn').write_text(candidate['model'], encoding='utf-8')
                    metadata = {key: candidate[key] for key in ('kind', 'justification', 'mapping') if key in candidate}
                preparation = round(time.monotonic() - begin, 6)
                preparing_candidate = False
                # Keep each solver transcript and assignment with the exact model used.
                trial = target / f'run-{number:03d}'
                trial.mkdir()
                shutil.copyfile(target / 'model.mzn', trial / 'model.mzn')
                shutil.copyfile(target / 'instance.dzn', trial / 'instance.dzn')
                stage(f'C · 第 {number} 轮 CP-SAT 求解')
                run = solve(trial, **parameters, **solver_options)
                model_hash = file_hash(trial / 'model.mzn')
                run.update(metadata, generation_seconds=generation, candidate_preparation_seconds=preparation,
                           directory=str(trial.relative_to(output)), model_sha256=model_hash,
                           model_changed=model_hash != baseline_model_hash)
                if (trial / 'model.fzn').is_file():
                    run['fzn_sha256'] = file_hash(trial / 'model.fzn')
                _write_mapping(trial, model, run)
                if run.get('values') is not None:
                    stage(f'C · 第 {number} 轮回验原始 MIP')
                verify_run(run, model, source, trial, options.checker)
                # Never let a bound from a numerically scaled diagnostic model direct a C repair.
                checks = {k: g for k, g in groups.items() if k != 'B' or not direct}
                conflict = compare(run, checks, model.sense)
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
            except LLMRequestError as exc:
                # Network and authorization errors are not modeling mistakes. Never
                # pass an HTTP response body back to the model as repair evidence.
                run.update(status='ERROR', diagnostic=str(exc), failure_reason=str(exc)[:4000],
                           repair_requested=False, generation_seconds=round(time.monotonic() - begin, 6))
                feedback = None
                stage('C · 模型服务请求失败，请检查接口、权限或限额')
            except (OSError, ValueError) as exc:
                if client is not None and preparing_candidate:
                    generation = round(time.monotonic() - begin, 6)
                run.update(status='ERROR', diagnostic=str(exc), generation_seconds=generation)
                feedback = str(exc)
            run['attempt'] = number
            if feedback:
                run['failure_reason'] = feedback[:4000]
                run['repair_requested'] = bool(client and number <= options.repairs)
                stage('C · 校验或生成失败，准备反馈' if run['repair_requested'] else 'C · 校验或生成失败')
            attempts.append(run)
            if not feedback:
                break
        report['candidate_source'] = ('frozen_run' if frozen is not None else
                                      'live_llm' if client is not None else 'supplied_candidate')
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
    for key, run in groups.items():
        in_original_units = key == 'A' or (key == 'B' and direct)
        annotate_performance(run, objective_scale=1 if in_original_units else model.objective_scale,
                             limit_seconds=options.seconds, checkpoints=options.checkpoints, sense=model.sense)
    report['primary_comparison'] = primary_comparison(report)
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
