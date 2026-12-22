# Excerpts of the public-r2 selection release. See LICENSE.
import time, math, json, hashlib
from fractions import Fraction
from pathlib import Path
from .checker import write_miplib_solution, check_original
from .catalog import is_lesson, looks_like_answer, _MZN_SOURCE, _OUTPUT_NAME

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
        if not native and model.objective_reduction:
            run['original_bound'] = str(model.objective_reduction.decode(bound, bound_sense=model.sense))
        else:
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
            agrees = model.solver_objective(objective) == run['objective']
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


def _public_evidence(evidence):
    """Keep the actual task inputs. Avoid exposing file/instance names and known result artefacts."""
    kept = {}
    for name, content in evidence.items():
        suffixes = {ext.lower() for ext in Path(str(name)).suffixes}
        if (is_lesson(name, content) or looks_like_answer(content) or _MZN_SOURCE.search(content)
                or _OUTPUT_NAME.search(Path(str(name)).name)
                or suffixes & {'.mzn', '.fzn', '.sol', '.solu', '.log', '.json', '.jsonl', '.html'}):
            continue
        kept[name] = content
    return kept


def _prompt_evidence(evidence):
    return {(k if k in ('original.mps', 'B-linear/model.fzn', 'catalog-description')
             else f'input-{i+1}'): value for i,(k,value) in enumerate(evidence.items())}


