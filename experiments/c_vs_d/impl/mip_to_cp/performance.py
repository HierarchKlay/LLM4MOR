"""Time-budget observations and paired comparisons in the original objective units."""
from fractions import Fraction
import math

from .gaps import gaps


def _time(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _admissible(run):
    return (run.get('status') in ('UNKNOWN', 'FEASIBLE', 'OPTIMAL', 'INFEASIBLE', 'UNBOUNDED')
            and (run.get('official_checker') or {}).get('accepted') is not False
            and run.get('verification') != 'FAIL' and not run.get('contradiction')
            and run.get('audit', {}).get('status') != 'FAIL'
            and run.get('reference_comparison', {}).get('status') != 'CONTRADICTION'
            and (run['status'] not in ('FEASIBLE', 'OPTIMAL')
                 or (run.get('verification') == 'PASS' and run.get('original_objective') is not None)))


def annotate_performance(run, *, objective_scale, limit_seconds, checkpoints, sense, objective_reduction=None):
    """Attach wall-clock snapshots. Validation occurs later in real time and applies to final x only."""
    if sense not in ('min', 'max') or objective_scale <= 0:
        raise ValueError('Invalid objective sense or scale')
    cutoffs = sorted({limit_seconds, *(s for s in checkpoints if 0 < s <= limit_seconds)})
    admissible = _admissible(run)
    finished = run.get('seconds')
    proof_time = run.get('proof_seconds')
    if not _time(proof_time):
        proof_time = finished
    final_value = run.get('original_objective') if run.get('verification') == 'PASS' else None
    events = sorted((e for e in run.get('progress', []) if _time(e.get('seconds'))),
                    key=lambda e: e['seconds'])
    coverage = run.get('progress_complete', False)
    empty_result = run.get('status') in ('UNKNOWN', 'INFEASIBLE') and final_value is None

    earliest = run.get('first_solution_seconds')
    observed = [e['seconds'] for e in events if e.get('objective') is not None]
    if not _time(earliest) and coverage and observed:
        earliest = observed[0]
    first = earliest if admissible and _time(earliest) and earliest <= limit_seconds else None
    if final_value is not None and _time(finished):
        observed.append(finished)
    if run.get('status') == 'OPTIMAL' and final_value is not None and _time(proof_time):
        observed.append(proof_time)
    upper = min(observed, default=None)
    if not admissible or upper is None or upper > limit_seconds:
        upper = None
    if not admissible:
        timing = 'excluded'
    elif first is not None:
        timing = 'observed'
        upper = first
    elif upper is not None:
        timing = 'upper_bound_only'
    elif run.get('status') == 'INFEASIBLE' and _time(proof_time) and proof_time <= limit_seconds:
        timing = 'proven_infeasible'
    elif empty_result or coverage or (_time(earliest) and earliest > limit_seconds):
        timing = 'no_incumbent_by_budget'
    else:
        timing = 'unobserved'

    best = min if sense == 'min' else max
    stronger_bound = max if sense == 'min' else min
    pos = 0
    incumbent = bound = None
    verified = False
    snapshots = []
    for cutoff in cutoffs:
        while admissible and pos < len(events) and events[pos]['seconds'] <= cutoff:
            e = events[pos]
            pos += 1
            if e.get('bound') is not None:
                value = (objective_reduction.decode(e['bound'], bound_sense=sense) if objective_reduction
                         else Fraction(str(e['bound'])) / objective_scale)
                bound = value if bound is None else stronger_bound(bound, value)
            if e.get('objective') is None:
                continue
            matches = bool(e.get('final_incumbent')) and final_value is not None
            if matches:
                value = Fraction(final_value)
            elif objective_reduction:
                value = objective_reduction.decode(e['objective'])
            else:
                value = Fraction(str(e['objective'])) / objective_scale
            if incumbent is None or best(incumbent, value) != incumbent:
                incumbent, verified = value, matches
            elif matches and value == incumbent:
                verified = True

        returned = admissible and _time(finished) and finished <= cutoff
        proof = None
        if (admissible and not (run.get('gap_limited') or run.get('gap_termination'))
                and run['status'] in ('OPTIMAL', 'INFEASIBLE', 'UNBOUNDED')
                and _time(proof_time) and proof_time <= cutoff):
            proof = run['status']
        if returned and run.get('original_bound') is not None:
            bound = Fraction(run['original_bound'])
        if (returned or proof == 'OPTIMAL') and final_value is not None:
            incumbent, verified = Fraction(final_value), True
        if proof == 'OPTIMAL':
            bound = incumbent

        if not admissible:
            state = 'excluded'
        elif incumbent is not None:
            state = 'verified' if verified else 'solver_reported'
        elif empty_result or coverage or (_time(earliest) and earliest > cutoff):
            state = 'no_incumbent'
        else:
            state = 'unobserved'
        absolute, relative = gaps(incumbent, bound)
        snapshots.append({'seconds': cutoff, 'absolute_gap': absolute, 'relative_gap': relative, 'incumbent_status': state,
                          'original_objective': str(incumbent) if incumbent is not None else None,
                          'original_bound': str(bound) if bound is not None else None, 'proof_status': proof})
    final_gap = gaps(final_value, run.get('original_bound')) if admissible else (None, None)
    run['performance'] = dict(final_absolute_gap=final_gap[0], final_relative_gap=final_gap[1], sense=sense, limit_seconds=limit_seconds, checkpoints=snapshots,
                              first_solution_timing=timing, first_solution_seconds=first,
                              first_solution_upper_bound_seconds=upper)
