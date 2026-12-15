"""Post-run comparison of two methods. Never used in formulation or repair."""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
import math
from statistics import median


PAIRS = ('AC', 'AB', 'BC')
LABELS = {'A': 'A · HiGHS', 'C': 'C · 重构 CP', 'B': 'B · 线性 CP'}


def _positive(x):
    return type(x) in (float, int) and x > 0 and math.isfinite(x)


def shifted_mean(times, shift=1.0):
    """Shifted geometric mean in seconds. Empty samples have no estimate."""
    if not _positive(shift):
        raise ValueError('SGM 平移量须为正数')
    if not times:
        return None
    if not all(_positive(t) for t in times):
        raise ValueError('SGM 需要有限的正用时')
    # Stable also when all timings are much smaller than the shift.
    return shift * math.expm1(math.fsum(math.log1p(t / shift) for t in times) / len(times))


def select_cases(rows, pair, tier='', kind=''):
    if pair not in PAIRS:
        raise ValueError('请选择 AC、AB 或 BC')
    if kind and (kind not in ('feasible_set', 'optimality_only') or 'C' not in pair):
        raise ValueError('请为包含 C 的对照选择有效的重构类别')
    return [row for row in rows if (not tier or tier in (row.get('tier'), row.get('subtier')))
            and (not kind or row.get('C', {}).get('kind') == kind)]


def _objective(group):
    if group.get('verification') != 'PASS':
        return None
    try:
        return Fraction(str(group['original_objective']))
    except (KeyError, ValueError, ZeroDivisionError):
        return None


def _assess(group, row):
    """Exclude bad proofs; do not classify model/API errors as timeouts."""
    if not group:
        return 'absent', None
    if (group.get('verification') == 'FAIL' or group.get('contradiction')
            or group.get('audit', {}).get('status') == 'FAIL'
            or group.get('reference_comparison', {}).get('status') == 'CONTRADICTION'):
        return 'invalid', None
    status = group.get('status')
    if status in ('INFEASIBLE', 'UNBOUNDED'):
        return 'no_optimum', None
    if status not in ('OPTIMAL', 'FEASIBLE', 'UNKNOWN'):
        return 'error', None
    perf = group.get('performance') or {}
    points = perf.get('checkpoints') or []
    limit = perf.get('limit_seconds') or (row.get('protocol') or {}).get('seconds')
    if not points or not _positive(limit) or points[-1].get('seconds') != limit:
        return 'no_checkpoint', None
    final = points[-1]
    if 'proof_status' not in final or not final.get('incumbent_status'):
        return 'no_checkpoint', None
    if final.get('incumbent_status') == 'excluded':
        return 'invalid', None
    if status in ('FEASIBLE', 'OPTIMAL') and _objective(group) is None:
        return 'invalid', None
    if (status == 'OPTIMAL' and final.get('proof_status') == 'OPTIMAL'
            and final.get('incumbent_status') == 'verified'):
        return 'solved', limit
    return 'unproved', limit


def _observe(row, pair, clock):
    groups = [row.get(k) or {} for k in pair]
    states, limits = zip(*(_assess(g, row) for g in groups))
    costs = [g.get('seconds') for g in groups]
    if clock == 'route':
        costs[1] = (row.get('primary_comparison') or {}).get('candidate_route_seconds')
    conflict = (all(g.get('status') == 'OPTIMAL' and _objective(g) is not None for g in groups)
                and _objective(groups[0]) != _objective(groups[1]))
    # Do not award the other solver a win for a missing time or unresolved dispute.
    issue = None
    if (row.get('protocol') or {}).get('relative_gap_limit', 0) or any(g.get('gap_termination') for g in groups):
        # A tolerance-qualified result is not a full-budget censored proof attempt.
        issue = 'positive_gap'
    elif conflict:
        issue = 'objective_conflict'
    elif all(limits) and limits[0] != limits[1]:
        issue = 'different_limits'
    elif any(s == 'solved' and not _positive(t) for s, t in zip(states, costs)):
        issue = 'missing_time'
    elif 'no_checkpoint' in states:
        issue = 'no_checkpoint'
    times = [t if s == 'solved' and not issue else None for t, s in zip(costs, states)]
    best = min((t for t in times if t is not None), default=None)
    cap = limits[0] if not issue and all(limits) and clock == 'solver' else None
    protocol = row.get('protocol') or {}
    result = dict(instance=row['instance'], tier=row.get('subtier') or row.get('tier'),
                  kind=row.get('C', {}).get('kind'), source=row.get('candidate_source'),
                  status=row.get('status'), issue=issue, cap_seconds=cap,
                  seed=protocol.get('seed'), workers=protocol.get('workers'), jobs=protocol.get('jobs', 1),
                  generation_seconds=row.get('candidate_generation_seconds'),
                  route_seconds=(row.get('primary_comparison') or {}).get('candidate_route_seconds'))
    for key, group, value, state in zip(pair, groups, times, states):
        source = group.get('reused_from') or {}
        result[key] = dict(state='unranked' if issue and state == 'solved' else state,
                           reused_from=source.get('run_id'), jobs=source.get('jobs', result['jobs']),
                           status=group.get('status'), verification=group.get('verification'),
                           version=group.get('version') or group.get('solver_version'),
                           limit_seconds=(group.get('performance') or {}).get('limit_seconds'),
                           wall_seconds=group.get('seconds'), bound=group.get('original_bound'),
                           objective=group.get('original_objective'), seconds=value,
                           ratio=value / best if value else None)
    return result


def compare_batch(rows, *, pair='AC', clock='solver', shift=1, tier='', kind=''):
    """Use the selected archive rows as the denominator, even on double failure."""
    if clock not in ('solver', 'route') or (clock == 'route' and pair != 'AC'):
        raise ValueError('含生成与修复的路线用时只适用于 A/C')
    try:
        shift = float(shift)
    except (ValueError, TypeError, OverflowError):
        raise ValueError('请填写有效的 SGM 平移量') from None
    if not (1e-6 <= shift <= 1e6):
        raise ValueError('SGM 平移量须在 0.000001 至 1000000 秒之间')
    selected = select_cases(rows, pair, tier, kind)
    observations = [_observe(row, pair, clock) for row in selected]
    matched = [o for o in observations if all(o[k]['seconds'] is not None for k in pair)]
    capped = [o for o in observations if o['cap_seconds'] is not None]
    caps = {o['cap_seconds'] for o in capped}
    cap = next(iter(caps)) if len(caps) == 1 else None
    if cap is None:
        capped = []
    labels = dict(LABELS)
    if any(r.get('B', {}).get('numeric_mode') == 'ortools_mip_scaling' for r in selected):
        labels['B'] = 'B · 原生 SAT'
    if clock == 'route':
        labels['C'] = 'C · 含生成与修复'
    metrics, series = {}, []
    for k in pair:
        ratios = sorted(o[k]['ratio'] for o in observations if o[k]['ratio'] is not None)
        times = [o[k]['seconds'] for o in matched]
        limited = [min(o[k]['seconds'] or cap, cap) for o in capped]
        series.append(dict(key=k, label=labels[k], ratios=ratios))
        metrics[k] = dict(label=labels[k], solved=len(ratios), fastest=ratios.count(1),
                          paired_sgm=shifted_mean(times, shift), capped_sgm=shifted_mean(limited, shift),
                          median_seconds=median(times) if times else None,
                          states=dict(Counter(o[k]['state'] for o in observations)))
    left, right = pair
    a, b = metrics[left], metrics[right]
    return {
        'pair': pair, 'clock': clock, 'shift_seconds': shift, 'tier': tier, 'kind': kind,
        'total': len(observations), 'matched': len(matched), 'capped': len(capped), 'cap_seconds': cap,
        'mixed_limits': len(caps) > 1,
        'both_unsolved': len(observations) - a['solved'] - b['solved'] + len(matched),
        'paired_ratio': a['paired_sgm'] / b['paired_sgm'] if matched else None,
        'capped_ratio': a['capped_sgm'] / b['capped_sgm'] if capped else None,
        'issues': dict(Counter(o['issue'] for o in observations if o['issue'])),
        'sources': dict(Counter(o['source'] for o in observations if o['source'])),
        'metrics': metrics, 'profile': {'total': len(observations), 'series': series},
        'observations': observations,
    }
