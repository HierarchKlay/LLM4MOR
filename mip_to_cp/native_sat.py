"""Optional OR-Tools MPS → ModelBuilder → SAT baseline in original units."""

import gzip
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def _empty():
    return dict(backend='OR-Tools ModelBuilder/SAT', version=None, status='ERROR',
                solver_status=None, seconds=0.0, input_seconds=0.0, read_model_seconds=0.0,
                solve_seconds=0.0, objective=None, bound=None, values=None, diagnostic='',
                applied_options={}, progress=[], progress_complete=False, first_solution_seconds=None)


def _validate_input(model, source):
    if not model.num_variables():
        raise ValueError('OR-Tools read no columns from the original MPS')
    if any(not model.var_is_integral(j) for j in range(model.num_variables())):
        raise ValueError('OR-Tools found a noninteger column in the MPS')
    # The native reader recognizes OBJSENSE, but silently ignores a leading
    # *SENSE:Maximize extension. Reject inconsistent imports before optimizing.
    opener = gzip.open if source.suffix.lower() == '.gz' else open
    with opener(source, 'rb') as stream:
        for line in stream:
            header = line.strip().upper()
            if header == b'ROWS':
                break
            if header.startswith(b'*SENSE:'):
                sense = header.partition(b':')[2].strip()
                if sense not in ((b'MAX', b'MAXIMIZE') if model.maximize() else (b'MIN', b'MINIMIZE')):
                    raise ValueError('OR-Tools ignored the MPS *SENSE directive; use OBJSENSE')


def _collect(result, model, solver):
    name = solver.status().name
    result['solver_status'] = name
    result['diagnostic'] = solver.status_string() or name
    if name not in ('OPTIMAL', 'FEASIBLE'):
        result['status'] = {'NOT_SOLVED': 'UNKNOWN', 'CANCELLED_BY_USER': 'UNKNOWN',
                            'INFEASIBLE': 'INFEASIBLE', 'UNBOUNDED': 'UNBOUNDED',
                            'SOLVER_TYPE_UNAVAILABLE': 'UNAVAILABLE'}.get(name, 'ERROR')
        return
    # Read optional protobuf fields explicitly: unset scalar getters can return
    # zero, which is a perfectly valid objective and cannot signal "missing".
    response = solver.response()
    if (not solver.has_solution() or len(response.variable_value) != model.num_variables()
            or not response.HasField('objective_value') or not math.isfinite(response.objective_value)):
        raise ValueError('OR-Tools reported a solution without a complete, finite incumbent')
    values = {}
    for j, value in enumerate(response.variable_value):
        column = model.var_name(j)
        if not column or column in values or not math.isfinite(value):
            raise ValueError(f'OR-Tools returned an invalid column name or value at index {j}')
        values[column] = value
    objective = response.objective_value
    bound = (response.best_objective_bound if response.HasField('best_objective_bound')
             and math.isfinite(response.best_objective_bound) else None)
    # ModelBuilder exposes no timed incumbent callback. A log line at 0.00s
    # excludes part of the MIP conversion and is not a measured first solve.
    point = dict(seconds=result['seconds'], objective=objective, final_incumbent=True)
    if bound is not None:
        point['bound'] = bound
    result.update(status=name, values=values, objective=objective, bound=bound, progress=[point])
    if name == 'OPTIMAL' and result['applied_options'].get('relative_gap_limit', 0) > 0:
        # A tolerance-qualified optimum is not an exact optimality certificate.
        result.update(status='FEASIBLE', gap_termination=True)


def _worker(source, seconds, workers, seed, relative_gap=0.0, detailed_logs=False):
    result = _empty()
    try:
        import ortools
        from ortools.linear_solver.python import model_builder_helper as mb
        from ortools.sat.sat_parameters_pb2 import SatParameters
    except (ImportError, OSError) as exc:
        result.update(status='UNAVAILABLE', diagnostic=f'Could not load OR-Tools Python SAT: {exc}')
        return result

    # Match solve_mip: library discovery/import is outside the engine clock.
    started = time.perf_counter()
    search = None
    try:
        result['version'] = ortools.__version__
        solver = mb.ModelSolverHelper('sat')
        if not solver.solver_is_supported():
            result.update(status='UNAVAILABLE', diagnostic='OR-Tools does not provide the SAT backend')
            return result
        model = mb.ModelBuilderHelper()
        begin = time.perf_counter()
        if not source.is_file() or not model.import_from_mps_file(str(source)):
            raise ValueError(f'OR-Tools could not import the original MPS {source.name}')
        result.update(read_model_seconds=time.perf_counter() - begin, model_columns=model.num_variables(),
                      model_rows=model.num_constraints(), model_sense='max' if model.maximize() else 'min',
                      objective_offset=model.objective_offset())
        _validate_input(model, source)
        params = SatParameters(num_workers=workers, random_seed=seed, absolute_gap_limit=0.0,
                               relative_gap_limit=relative_gap, log_search_progress=True, log_to_stdout=True,
                               log_subsolver_statistics=detailed_logs)
        solver.set_solver_specific_parameters(str(params))
        solver.enable_output(True)
        remaining = seconds - (time.perf_counter() - started)
        if remaining <= 0:
            result.update(status='UNKNOWN', diagnostic='Wall time limit reached before native SAT search')
            return result
        solver.set_time_limit_in_seconds(remaining)
        result['applied_options'] = dict(num_workers=workers, random_seed=seed, max_time_in_seconds=remaining,
                                         relative_gap_limit=relative_gap, absolute_gap_limit=0.0,
                                         mip_wanted_precision=params.mip_wanted_precision,
                                         mip_drop_tolerance=params.mip_drop_tolerance,
                                         mip_presolve_level=params.mip_presolve_level,
                                         log_search_progress=True, log_subsolver_statistics=detailed_logs)
        search = time.perf_counter()
        solver.solve(model)
    finally:
        ended = time.perf_counter()
        result['seconds'] = ended - started
        result['input_seconds'] = (search if search is not None else ended) - started
        if search is not None:
            result['solve_seconds'] = ended - search

    _collect(result, model, solver)
    return result


def solve_native_sat(path: Path, directory: Path, *, seconds: float, workers: int, seed: int = 0,
                     relative_gap: float = 0.0, detailed_logs: bool = False) -> dict:
    """Solve the original MPS, delegating floating coefficient handling to OR-Tools."""
    result = _empty()
    if (type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds < 0
            or type(workers) is not int or not 1 <= workers <= 2147483647
            or type(seed) is not int or not 0 <= seed <= 2147483647):
        result['diagnostic'] = 'Invalid wall time, worker count or seed'
        return result
    if type(relative_gap) not in (float, int) or not 0 <= relative_gap < 1 or type(detailed_logs) is not bool:
        result['diagnostic'] = 'Expected relative_gap in [0, 1) and boolean detailed_logs'
        return result
    if importlib.util.find_spec('ortools') is None:
        result.update(status='UNAVAILABLE',
                      diagnostic='Native SAT needs the ortools Python package (tested with ortools==9.15.6755)')
        return result
    if not seconds:
        result.update(status='UNKNOWN', diagnostic='No time available to read the MPS')
        return result

    # ModelBuilder 9.15 cannot reliably install a Python log callback. Isolate
    # its C++ stdout/stderr without redirecting the dashboard or other jobs.
    flags = [flag for flag, enabled in (('-E', sys.flags.ignore_environment),
                                       ('-S', sys.flags.no_site), ('-s', sys.flags.no_user_site)) if enabled]
    env = {k: v for k, v in os.environ.items() if k not in ('LLM_API_KEY', 'OPENAI_API_KEY')}
    directory = Path(directory).resolve()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as work:
            target = Path(work) / 'response.json'
            command = [sys.executable, *flags, '-B', str(Path(__file__).resolve()), str(Path(path).resolve()),
                       str(target), str(seconds), str(workers), str(seed), str(relative_gap), str(int(detailed_logs))]
            with (directory / 'solver.log').open('wb') as log, (directory / 'solver.stderr').open('wb') as err:
                process = subprocess.run(command, stdout=log, stderr=err, env=env, timeout=seconds + 15)
            if process.returncode:
                raise RuntimeError(f'OR-Tools SAT process exited with {process.returncode}; see solver.stderr')
            with target.open(encoding='utf-8') as stream:
                answer = json.load(stream)
            # The isolated worker runs this file as a script, without a package context.
            from .runner import _check_workers
            from .solver_stats import solver_stats
            with (directory / 'solver.log').open('rb') as log:
                for line in log.read(128 * 1024).splitlines():
                    if line.startswith(b'Parameters: '):
                        answer['backend_parameters'] = line[12:].decode('utf-8', errors='replace')
                        break
            _check_workers(answer, workers)
            answer['solver_stats'] = solver_stats(answer, directory)
            return answer
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        result['diagnostic'] = str(exc)
        return result


if __name__ == '__main__':
    _, original, destination, limit, threads, random_seed, gap, detailed = sys.argv
    try:
        answer = _worker(Path(original), float(limit), int(threads), int(random_seed), float(gap), bool(int(detailed)))
    except (OSError, EOFError, ValueError, RuntimeError, TypeError, OverflowError, AttributeError) as error:
        answer = _empty()
        answer['diagnostic'] = str(error)
    with Path(destination).open('w', encoding='utf-8') as output:
        json.dump(answer, output, allow_nan=False)
