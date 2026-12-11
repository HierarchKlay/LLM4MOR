"""Compare projections and conditional objectives inside a tiny original integer box."""
from itertools import product
from pathlib import Path
import shutil
import tempfile
import time

from backends.minizinc.contracts import tokens
from backends.minizinc.solution import items
from .runner import solve


_SCOPE = ('Checks this candidate on this instance, including projections outside the original '
          'box and objective agreement for all auxiliary extensions. A pass requires a solver '
          'infeasibility proof for the violation query and a completed original-box enumeration.')


def _violation_model(source, model):
    """Lift the actual solve expression once, then search for a bad projection or value."""
    goal = 'mipcp_audit_candidate_goal'
    while goal in source:
        goal += '_'
    statements = items(source)
    found = False
    for index, statement in enumerate(statements):
        terms = list(tokens(statement))
        if not terms or terms[0][0] != 'solve':
            continue
        if found:
            raise ValueError('Multiple solve items in audit candidate')
        depth = 0
        for token, _, end in terms[1:]:
            if depth == 0 and token in ('minimize', 'maximize'):
                expression = statement[end:terms[-1][1]]
                statements[index] = f'var int: {goal} = ({expression}\n);\n{statement[:end]} {goal};'
                found = True
                break
            depth += (token in ('[', '{', '(')) - (token in (']', '}', ')'))
    if not found:
        raise ValueError('No integer optimization solve item in audit candidate')
    n = len(model.bounds)
    lo, hi = zip(*model.bounds)
    cost = [int(c * model.objective_scale) for c in model.costs]
    offset = int(model.constant * model.objective_scale)
    # Clamping is the identity inside the original box. It keeps the audit's own
    # expression bounded even if the candidate incorrectly enlarged x's domain.
    statements.append(f"""constraint if index_set(x) != 1..{n} then true else
        let {{
          array[1..{n}] of int: audit_l = {list(lo)};
          array[1..{n}] of int: audit_u = {list(hi)};
          array[1..{n}] of int: audit_c = {cost};
        }} in
          exists(j in 1..{n})(x[j] < audit_l[j] \\/ x[j] > audit_u[j])
          \\/ {goal} != {offset} + sum(j in 1..{n})(
                audit_c[j] * min(audit_u[j], max(audit_l[j], x[j])))
        endif;""")
    return '\n'.join(statements)


def audit(model, directory: Path, *, kind: str, limit: int, minizinc: str, solver: str,
          seconds: float, workers: int, seed: int = 0, cp_search: str = 'free') -> dict:
    start = time.monotonic()
    deadline = start + seconds
    report = dict(status='INCONCLUSIVE', diagnostic='', scope=_SCOPE, kind=kind,
                  checked=0, original_feasible=0, candidate_feasible=0, pruned=0,
                  box_size=None, original_best_scaled=None, candidate_best_scaled=None,
                  counterexample=None, violation_status='NOT_RUN', seconds=0.0)

    def finish(status, message, point=None):
        report.update(status=status, diagnostic=message,
                      counterexample=None if point is None else list(point),
                      seconds=round(time.monotonic() - start, 6))
        return report

    if kind not in ('feasible_set', 'optimality_only'):
        return finish('INCONCLUSIVE', f'Unknown equivalence claim: {kind}')
    if limit <= 0:
        return finish('SKIPPED', 'Enumeration disabled')
    size = 1
    for lo, hi in model.bounds:
        size *= hi - lo + 1
        if size > limit:
            return finish('SKIPPED', f'Original box exceeds {limit} assignments')
    report['box_size'] = size
    better = min if model.sense == 'min' else max
    expected_method = 'minimize' if model.sense == 'min' else 'maximize'

    def update_best(key, value):
        previous = report[key]
        report[key] = value if previous is None else better(previous, value)

    original_best_point = None
    directory = Path(directory)
    try:
        candidate = (directory / 'model.mzn').read_text(encoding='utf-8')
        domains = (range(lo, hi + 1) for lo, hi in model.bounds)
        with tempfile.TemporaryDirectory(prefix='mipcp-pins-') as scratch:
            pin = Path(scratch)
            shutil.copyfile(directory / 'instance.dzn', pin / 'instance.dzn')
            def run_probe(source):
                (pin / 'model.mzn').write_text(source, encoding='utf-8')
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return dict(status='UNKNOWN', values=None, diagnostic='Audit wall time limit reached')
                return solve(pin, minizinc=minizinc, solver=solver, seconds=remaining,
                             workers=workers, deadline=deadline, seed=seed, cp_search=cp_search)

            violation = run_probe(_violation_model(candidate, model))
            report['violation_status'] = violation['status']
            witness = violation['values']
            if witness is not None:
                try:
                    original = model.verify(witness) * model.objective_scale
                except ValueError as error:
                    return finish('FAIL', 'Candidate projection is invalid: ' + str(error), witness)
                if original != violation['objective']:
                    return finish('FAIL', 'An auxiliary extension changes the scaled objective: '
                                  f'candidate {violation["objective"]}, original {original}', witness)
                # This includes an invalid index set even when its exported array has the right length.
                return finish('FAIL', 'Candidate admits a projection violating the public x interface', witness)
            if violation['status'] != 'INFEASIBLE':
                return finish('INCONCLUSIVE', f'Violation query returned {violation["status"]}: '
                              + violation['diagnostic'])
            for point in product(*domains):
                if time.monotonic() >= deadline:
                    return finish('INCONCLUSIVE', 'Audit wall time limit reached')
                values = list(point)
                try:
                    original = model.verify(values) * model.objective_scale
                except ValueError:
                    original = None
                result = run_probe(candidate + f'\nconstraint x = {values};\n')
                report['checked'] += 1
                if original is not None:
                    report['original_feasible'] += 1
                    previous = report['original_best_scaled']
                    update_best('original_best_scaled', int(original))
                    if previous != report['original_best_scaled']:
                        original_best_point = values
                witness = result['values']
                if witness is not None:
                    report['candidate_feasible'] += 1
                    if witness != values:
                        return finish('FAIL', 'Candidate output differs from its pinned assignment', point)
                    if original is None:
                        return finish('FAIL', 'Candidate admits an original-infeasible assignment', point)
                    if result['objective'] != original:
                        return finish('FAIL', 'Candidate and original scaled objectives differ', point)
                    update_best('candidate_best_scaled', result['objective'])

                status = result['status']
                if status == 'INFEASIBLE' and original is not None:
                    report['pruned'] += 1
                    if kind == 'feasible_set':
                        return finish('FAIL', 'Candidate removed an original-feasible assignment', point)
                elif status not in ('INFEASIBLE', 'OPTIMAL'):
                    return finish('INCONCLUSIVE',
                                  f'Pin {values} returned {status}: {result["diagnostic"]}')
                if status == 'OPTIMAL':
                    if witness is None or not result.get('method'):
                        return finish('INCONCLUSIVE', 'Missing optimal assignment or solver objective sense')
                    if result['method'] != expected_method:
                        return finish('FAIL', 'Candidate uses a different optimization direction', point)
    except (OSError, ValueError) as error:
        return finish('INCONCLUSIVE', str(error))
    if report['original_best_scaled'] != report['candidate_best_scaled']:
        return finish('FAIL', 'Candidate did not retain an original optimum inside the box',
                      original_best_point)
    return finish('PASS', 'All original-box assignments checked for the stated claim')
