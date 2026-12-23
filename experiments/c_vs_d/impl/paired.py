"""Budget-matched CP (C) versus MIP (D) observations.

The fixed cohort retains its historical C. Additional instances require two
independent submissions. Score only the last candidate of each submission.
Never substitute A, compiler controls or reference objectives for missing data.
"""
from collections import Counter
import csv
from fractions import Fraction
from io import StringIO
from math import exp, fsum, isfinite, log

CUTOFFS = (60, 300)
STRATA = ('feasible_set', 'optimality_only', 'unchanged', 'unknown')
PAIRED = ('both', 'C_only', 'D_only', 'neither')
UNPAIRED = ('pending', 'not_ready', 'failed', 'conflict')
METRICS = ('time', 'objective', 'reported', 'bound', 'gap')
FIELDS = ('proof', 'proof_seconds', 'objective', 'bound', 'gap',
          'incumbent_status', 'kind', 'changed')


def _q(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError, OverflowError):
        return None


def _time(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def _winner(c, d, smaller=True):
    if c is None or d is None:
        return None
    if c == d:
        return 'tie'
    return 'C' if (c < d) == smaller else 'D'


def _gap(point):
    """Only rank gaps from checked assignments. Do arithmetic before rounding."""
    if point['incumbent_status'] != 'verified':
        return None
    p, b = _q(point['objective']), _q(point['bound'])
    if p is None or b is None:
        return None
    return abs(p - b) / max(1, abs(p))


def _snapshot(run, cutoff):
    perf = run.get('performance') or {}
    matches = [p for p in (perf.get('checkpoints') or []) if p.get('seconds') == cutoff]
    snap = matches[0] if len(matches) == 1 and 'proof_status' in matches[0] else {}
    proof = snap.get('proof_status')
    elapsed = run.get('proof_seconds')
    if not _time(elapsed):
        elapsed = run.get('seconds')
    point = dict(proof=proof, proof_seconds=elapsed if proof and _time(elapsed) and elapsed <= cutoff else None,
                 objective=snap.get('original_objective'), bound=snap.get('original_bound'),
                 incumbent_status=snap.get('incumbent_status'), kind=run.get('kind'),
                 changed=run.get('model_changed'))
    gap = _gap(point)
    point['gap'] = float(gap) if gap is not None else None
    return point


def _stratum(c, d):
    if any(p['changed'] is False for p in (c, d)):
        return 'unchanged'
    if any(p['changed'] is not True or p['kind'] not in ('feasible_set', 'optimality_only') for p in (c, d)):
        return 'unknown'
    return 'optimality_only' if 'optimality_only' in (c['kind'], d['kind']) else 'feasible_set'


def _conflict(run):
    return (run.get('contradiction') or run.get('reference_status') == 'CONTRADICTION'
            or (run.get('reference_comparison') or {}).get('status') == 'CONTRADICTION')


def _usable(run, point, sense, cutoff):
    perf = run.get('performance') or {}
    if (perf.get('sense') != sense or perf.get('limit_seconds') != CUTOFFS[-1]
            or run.get('valid') is False or run.get('watchdog') or run.get('inherited_from')
            or run.get('status') not in ('UNKNOWN', 'FEASIBLE', 'OPTIMAL', 'INFEASIBLE')
            or (run.get('official_checker') or {}).get('accepted') is False
            or run.get('checker_accepted') is False or run.get('verification') == 'FAIL'
            or (run.get('audit') or {}).get('status') == 'FAIL'):
        return False
    state = point['incumbent_status']
    if state not in ('verified', 'solver_reported', 'no_incumbent', 'unobserved'):
        return False
    if any(point[k] is not None and _q(point[k]) is None for k in ('objective', 'bound')):
        return False
    if (state in ('verified', 'solver_reported')) != (point['objective'] is not None):
        return False
    if run.get('status') in ('FEASIBLE', 'OPTIMAL') or state == 'verified':
        if run.get('verification') != 'PASS' or _q(run.get('original_objective')) is None:
            return False
    if state == 'verified' and _q(run['original_objective']) != _q(point['objective']):
        return False
    proof = point['proof']
    if proof is None:
        return True
    if (proof != run.get('status') or run.get('gap_limited') or run.get('gap_termination')
            or (_time(run.get('proof_seconds')) and run['proof_seconds'] > cutoff)):
        return False
    return ((proof == 'OPTIMAL' and state == 'verified') or
            (proof == 'INFEASIBLE' and point['objective'] is None))


def _inconsistent(c, d, minimize):
    checked = [_q(p['objective']) for p in (c, d) if p['incumbent_status'] == 'verified']
    for point in (c, d):
        if point['proof'] == 'INFEASIBLE' and checked:
            return '不可行结论与已回验的可行解冲突'
        bound = _q(point['bound'])
        for value in checked:
            if point['proof'] == 'OPTIMAL' and _winner(value, _q(point['objective']), minimize) == 'C':
                return '最优性结论与已回验目标冲突'
            # Keep the same tolerance as mip_to_cp.shared.compare for a floating dual bound.
            if bound is not None:
                violation = bound - value if minimize else value - bound
                if violation > max(Fraction(1), abs(value)) / 1_000_000:
                    return '候选模型的界排除了已回验的原问题解'
    return None


def _last(record):
    attempts = (record or {}).get('attempts') or []
    return attempts[-1] if attempts else {}


def _extra_issue(case, group, record, run, point, cutoff):
    """Only compare the same original MPS and canonical DZN on the same clock."""
    if (record.get('group') != group or record.get('instance', case['instance']) != case['instance']
            or any(not case.get(k) or record.get(k) != case[k] for k in ('source_sha256', 'dzn_sha256'))):
        return f'{group} 组别、算例或 MPS / DZN 指纹缺失或不一致'
    protocol = record.get('protocol') or {}
    if (protocol.get('seconds') != CUTOFFS[-1] or protocol.get('clock') != 'engine_input_wall'
            or not _time(run.get('seconds')) or (point['proof'] and point['proof_seconds'] is None)):
        return f'{group} 计时口径不符，或缺少 {cutoff} 秒内的证明时间'
    started = 'cp_started' if group == 'C' else 'highs_started'
    if run.get(started) is False or run.get('infrastructure_error') or run.get('api_error'):
        return f'{group} 未完成有效求解'
    return None


def _terminal(run):
    """Use late checked solutions only to detect contradictions, never to score."""
    verified = run.get('verification') == 'PASS' and _q(run.get('original_objective')) is not None
    return dict(incumbent_status='verified' if verified else None,
                objective=run.get('original_objective') if verified else None,
                bound=run.get('original_bound'),
                proof=run.get('status') if not run.get('gap_limited') and not run.get('gap_termination') else None)


def _row(case, results, ready, cutoff):
    extra = bool(case.get('extra'))
    name = case['instance']
    history = case.get('history') or {}
    linked = history.get('C') if extra else None
    groups = 'CD' if extra and not linked else 'D'
    records = {g: results.get((g, name)) for g in groups}
    c_run = _last(records['C']) if 'C' in records else case.get('C') or {}
    d_run = _last(records['D'])
    c, d = _snapshot(c_run, cutoff), _snapshot(d_run, cutoff)
    sense = (case.get('matrix') or {}).get('sense')
    row = dict(cohort='extra' if extra else 'fixed', tier=case.get('tier'), sense=sense,
               C=c, D=d, stratum=_stratum(c, d),
               D_over_C=None, **{k + '_winner': None for k in METRICS})

    d_record = records['D'] or {}
    d_protocol = d_record.get('protocol') or {}
    row['D_validation'] = d_protocol.get('d_validation','source_v2') if d_run else ''
    row['D_rechecked'] = bool(d_record.get('recheck')) if d_run else ''
    row['D_failure_stage'] = d_run.get('failure_stage','')
    for arm in ('A','C'):
        source = history.get(arm) or {}
        row[arm+'_source'] = ('linked' if source else 'fixed' if not extra else
                              'local' if arm=='C' and c_run else '')
        row[arm+'_original'] = source.get('original','')
        row[arm+'_batch'] = source.get('batch','')

    def finish(code, reason=''):
        return dict(row, code=code, reason=reason)

    missing = [g for g in groups if records[g] is None]
    for group, run, point in (('C', c_run, c), ('D', d_run, d)):
        if group in missing:
            continue
        if _conflict(run):
            return finish('conflict', f'{group} 与原问题、参考值或历史结果冲突，需复核')
        if group in records:
            record = records[group]
            if not run or record.get('valid') is not True:
                return finish('failed', f'{group} 运行或回验失败')
            if extra:
                issue = _extra_issue(case, group, record, run, point, cutoff)
                if issue:
                    return finish('failed', issue)
            elif (record.get('group', 'D') != 'D' or record.get('instance', name) != name
                  or any(record.get(key) and case.get(key) and record[key] != case[key]
                         for key in ('source_sha256', 'dzn_sha256'))):
                return finish('failed', '组别、算例或输入指纹不一致')
        if sense not in ('min', 'max') or not _usable(run, point, sense, cutoff):
            return finish('failed', f'{group} 口径不一致，或截点、回验记录缺失')
    if not ready and (missing or extra):
        return finish('not_ready', '输入未就绪，无法核对原始 MPS')
    if missing:
        return finish('pending', '等待 ' + '、'.join(missing) + ' 组运行')
    minimize = sense == 'min'
    if linked:
        if any(linked.get(k)!=case.get(k) or not case.get(k) for k in ('source_sha256','dzn_sha256')):
            return finish('failed','历史 C 与当前输入指纹不一致')
        pc, pd = linked.get('protocol') or {}, records['D']['protocol']
        if any(pc.get(k)!=pd.get(k) for k in ('clock','seconds','workers','seed','rel_gap','abs_gap','context')):
            return finish('failed','历史 C 与当前 D 的求解参数或取材口径不同')
        model=records['D'].get('llm_model')
        if model and linked.get('model') and model!=linked['model']:
            return finish('failed','历史 C 和 D 的模型标识不同，结果仅供查看')
        sc, sd = linked.get('sampling') or {}, records['D'].get('sampling') or {}
        if any(sc.get(k) and sc[k]!=sd.get(k) for k in ('first_task_sha256','sha256')):
            return finish('failed','历史 C 与 D 的已记录采样指纹不一致')
    if extra and not linked:
        pc, pd = records['C']['protocol'], records['D']['protocol']
        if any(pc.get(k) != pd.get(k) for k in ('workers', 'jobs', 'seed', 'rel_gap', 'abs_gap', 'context')):
            return finish('failed', 'C 与 D 的求解参数或取材口径不一致')
        sc, sd = (records[g].get('sampling') or {} for g in 'CD')
        if any(not sc.get(k) or sc.get(k) != sd.get(k) for k in ('first_task_sha256', 'sha256')):
            return finish('failed', 'C 与 D 的首轮输入或可查附件指纹缺失或不一致')
    if extra:
        if 'A' in history:
            for arm, run in [('C',c_run),('D',d_run)]:
                issue = _inconsistent(_terminal(case['A']), _terminal(run), minimize)
                if issue:
                    return finish('conflict','历史 A 与 '+arm+' 冲突 · '+issue)
        issue = _inconsistent(_terminal(c_run), _terminal(d_run), minimize)
        if issue:
            return finish('conflict', issue)
    issue = _inconsistent(c, d, minimize)
    if issue:
        return finish('conflict', issue)

    if c['proof'] and d['proof']:
        code = 'both'
        tc, td = c['proof_seconds'], d['proof_seconds']
        if tc and td:
            row.update(time_winner=_winner(tc, td), D_over_C=td / tc)
    elif c['proof'] or d['proof']:
        code = 'C_only' if c['proof'] else 'D_only'
    else:
        code = 'neither'

    if 'INFEASIBLE' not in (c['proof'], d['proof']):
        row['reported_winner'] = _winner(_q(c['objective']), _q(d['objective']), minimize)
        if c['incumbent_status'] == d['incumbent_status'] == 'verified':
            row['objective_winner'] = row['reported_winner']
        row['bound_winner'] = _winner(_q(c['bound']), _q(d['bound']), not minimize)
        row['gap_winner'] = _winner(_gap(c), _gap(d))
    return finish(code)


def _summary(rows):
    counts = Counter(r['code'] for r in rows)
    s = {code: counts[code] for code in PAIRED + UNPAIRED}
    valid = [r for r in rows if r['code'] in PAIRED]
    s.update(planned=len(rows), paired=len(valid))
    for group in ('C', 'D'):
        s[group + '_proved'] = s['both'] + s[group + '_only']
        for proof in ('OPTIMAL', 'INFEASIBLE'):
            s[group + '_only_' + proof.lower()] = sum(
                r['code'] == group + '_only' and r[group]['proof'] == proof for r in valid)
    for proof in ('OPTIMAL', 'INFEASIBLE'):
        s['both_' + proof.lower()] = sum(r['code'] == 'both' and r['C']['proof'] == proof for r in valid)
    times = Counter(r['time_winner'] for r in valid)
    ratios = [r['D_over_C'] for r in valid if r['D_over_C'] is not None]
    s.update(C_faster=times['C'], D_faster=times['D'], tie=times['tie'], matched_times=len(ratios),
             geomean_D_over_C=exp(fsum(map(log, ratios)) / len(ratios)) if ratios else None)
    for field in STRATA:
        s[field] = sum(r['stratum'] == field for r in valid)
    verified = Counter((r['C']['incumbent_status'] == 'verified', r['D']['incumbent_status'] == 'verified')
                       for r in valid if r['code'] == 'neither')
    s['neither_verified'] = dict(both=verified[True, True], C_only=verified[True, False],
                                 D_only=verified[False, True], neither=verified[False, False])
    for metric in ('objective', 'reported', 'bound', 'gap'):
        ranks = Counter(r[metric + '_winner'] or 'unranked' for r in valid if r['code'] == 'neither')
        s['neither_' + metric] = {k: ranks[k] for k in ('C', 'D', 'tie', 'unranked')}
    return s


def analyze(cases, results, sources=None):
    """Read the desk's {(group, instance): current report} without mutating it.

    Only paired observations contribute to proofs, times and stratum counts in
    summary. Coverage always has all selected names as its denominator.
    """
    cases = list(cases)
    report = {}
    for cutoff in CUTOFFS:
        rows = {}
        for case in cases:
            name = case['instance']
            if name in rows:
                raise ValueError('Duplicate instance across selected cases')
            rows[name] = _row(case, results, sources is None or name in sources, cutoff)
        strata = {label: _summary([r for r in rows.values() if r['stratum'] == label and r['code'] in PAIRED])
                  for label in STRATA}
        cohorts = {key: _summary([r for r in rows.values() if r['cohort'] == key]) for key in ('fixed', 'extra')}
        report[str(cutoff)] = dict(summary=_summary(rows.values()), rows=rows, strata=strata, cohorts=cohorts)
    return report


def csv_text(report):
    """UTF-8 with BOM. Keep original-unit rational numbers as text in the CSV."""
    buf = StringIO(newline='')
    writer = csv.writer(buf)
    keys = ['cohort', 'A_source', 'A_original', 'A_batch', 'C_source', 'C_original', 'C_batch', 'tier', 'sense', 'code', 'reason', 'stratum', 'D_over_C'] + [m + '_winner' for m in METRICS]
    versions = ['D_validation', 'D_rechecked', 'D_failure_stage']
    writer.writerow(['instance', 'seconds'] + keys + [g + '_' + k for g in 'CD' for k in FIELDS] + versions)
    for cutoff, block in report.items():
        for name, row in block['rows'].items():
            writer.writerow([name, cutoff] + [row[k] for k in keys] + [row[g][k] for g in 'CD' for k in FIELDS] + [row[k] for k in versions])
    return '\ufeff' + buf.getvalue()
