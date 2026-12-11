"""Time-budget observations and paired comparisons in the original objective units."""
from fractions import Fraction
from itertools import combinations
import math


def _time(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def _admissible(run):
    return (run.get('status') in ('UNKNOWN', 'FEASIBLE', 'OPTIMAL', 'INFEASIBLE', 'UNBOUNDED')
            and run.get('verification') != 'FAIL' and not run.get('contradiction')
            and run.get('audit', {}).get('status') != 'FAIL'
            and run.get('reference_comparison', {}).get('status') != 'CONTRADICTION'
            and (run['status'] not in ('FEASIBLE', 'OPTIMAL')
                 or (run.get('verification') == 'PASS' and run.get('original_objective') is not None)))


def annotate_performance(run, *, objective_scale, limit_seconds, checkpoints, sense):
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
                value = Fraction(str(e['bound'])) / objective_scale
                bound = value if bound is None else stronger_bound(bound, value)
            if e.get('objective') is None:
                continue
            matches = bool(e.get('final_incumbent')) and final_value is not None
            value = Fraction(final_value) if matches else Fraction(str(e['objective'])) / objective_scale
            if incumbent is None or best(incumbent, value) != incumbent:
                incumbent, verified = value, matches
            elif matches and value == incumbent:
                verified = True

        returned = admissible and _time(finished) and finished <= cutoff
        proof = None
        if (admissible and run['status'] in ('OPTIMAL', 'INFEASIBLE', 'UNBOUNDED')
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
        snapshots.append({'seconds': cutoff, 'incumbent_status': state,
                          'original_objective': str(incumbent) if incumbent is not None else None,
                          'original_bound': str(bound) if bound is not None else None, 'proof_status': proof})
    run['performance'] = dict(sense=sense, limit_seconds=limit_seconds, checkpoints=snapshots,
                              first_solution_timing=timing, first_solution_seconds=first,
                              first_solution_upper_bound_seconds=upper)


def _rank(left, right, sense):
    left = Fraction(left)
    right = Fraction(right)
    if left == right:
        return 'tie'
    return 'left_better' if (left < right) == (sense == 'min') else 'right_better'


def summarize_performance(results, checkpoints=None):
    """Count all selected cases and retain configured cutoffs even if every input was missing."""
    groups = ('A', 'B', 'C')
    pairs = tuple(combinations(groups, 2))
    cutoffs = set(checkpoints or ())
    cutoffs.update(snapshot['seconds'] for row in results for group in groups
                   for snapshot in row.get(group, {}).get('performance', {}).get('checkpoints', ()))
    tables = {
        cutoff: {
            'seconds': cutoff,
            'groups': {g: dict(verified=0, solver_reported=0, no_incumbent=0, unobserved=0,
                               excluded=0, no_record=len(results), proven_optimal=0) for g in groups},
            'reported_pairs': {f'{a}_{b}': dict(left_better=0, tie=0, right_better=0,
                                                unranked=len(results)) for a, b in pairs},
            'pairs': {f'{a}_{b}': dict(left_better=0, tie=0, right_better=0,
                                       left_only_verified=0, right_only_verified=0,
                                       neither_found=0, unranked=len(results)) for a, b in pairs},
        } for cutoff in sorted(cutoffs)
    }
    for row in results:
        current = {}
        for group in groups:
            metrics = row.get(group, {}).get('performance')
            if not metrics:
                continue
            for snap in metrics['checkpoints']:
                cutoff = snap['seconds']
                current.setdefault(cutoff, {})[group] = (snap, metrics['sense'])
                counts = tables[cutoff]['groups'][group]
                counts['no_record'] -= 1
                counts[snap['incumbent_status']] += 1
                counts['proven_optimal'] += int(snap['proof_status'] == 'OPTIMAL')
        for cutoff, observations in current.items():
            for a, b in pairs:
                if a not in observations or b not in observations:
                    continue
                (x, sense), (y, other_sense) = observations[a], observations[b]
                if sense != other_sense:
                    continue
                states = (x['incumbent_status'], y['incumbent_status'])
                # Intermediate assignments were not individually checked. Keep this comparison
                # separate even when both runs ultimately return a verified incumbent.
                if (all(state in ('solver_reported', 'verified') for state in states)
                        and row[a].get('verification') == row[b].get('verification') == 'PASS'):
                    comparison = tables[cutoff]['reported_pairs'][f'{a}_{b}']
                    comparison[_rank(x['original_objective'], y['original_objective'], sense)] += 1
                    comparison['unranked'] -= 1
                if states == ('verified', 'verified'):
                    outcome = _rank(x['original_objective'], y['original_objective'], sense)
                elif states == ('verified', 'no_incumbent'):
                    outcome = 'left_only_verified'
                elif states == ('no_incumbent', 'verified'):
                    outcome = 'right_only_verified'
                elif states == ('no_incumbent', 'no_incumbent'):
                    outcome = 'neither_found'
                else:
                    continue
                counts = tables[cutoff]['pairs'][f'{a}_{b}']
                counts['unranked'] -= 1
                counts[outcome] += 1
    return {'selected_cases': len(results), 'checkpoints': list(tables.values())}
