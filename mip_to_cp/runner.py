"""Run an emitted MiniZinc model with the installed OR-Tools CP-SAT backend."""

import json
import math
import os
from pathlib import Path
import signal
import subprocess
import time


_CP_SAT_IDS = ('cp-sat', 'com.google.or-tools', 'org.google.or-tools',
               'com.google.ortools', 'org.google.ortools', 'com.google.ortools.sat')
_ALIASES = {'default', 'ortools', 'or-tools', 'ortools-cp-sat', 'or-tools-cp-sat',
            'fzn-cp-sat', *_CP_SAT_IDS}


def _configuration(binary, requested, timeout):
    name = requested.lower()
    if name not in _ALIASES:
        raise ValueError(f'Expected an OR-Tools CP-SAT solver, got {requested!r}')
    command = [binary, '--solvers-json']
    probe = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=True)
    configs = json.loads(probe.stdout)
    for candidate in dict.fromkeys((name, *_CP_SAT_IDS)):
        for config in configs:
            if config['id'].lower() != candidate or candidate not in _CP_SAT_IDS:
                continue
            solver_name = ''.join(c for c in config['name'].lower() if c.isalnum())
            if 'ortools' in solver_name or 'cpsat' in solver_name:
                return config
    raise ValueError('No installed OR-Tools CP-SAT MiniZinc configuration found')


def _read_events(path, result, timed_out):
    """Validate the solution envelope and retain the last complete incumbent."""
    last_status = None
    errors = []
    with path.open('rb') as stream:
        for line in stream:
            if timed_out and not line.endswith(b'\n'):
                # The driver may have been interrupted halfway through this message.
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    break
            else:
                event = json.loads(line)
            kind = event['type']
            if kind == 'solution':
                payload = event['output']['json']
                values = payload.get('x')
                objective = payload.get('_objective')
                if not isinstance(values, list) or any(type(v) is not int for v in values):
                    raise ValueError('Expected an integer solution array named x in MiniZinc JSON')
                if type(objective) is not int:
                    raise ValueError('Expected an exact integer _objective in MiniZinc JSON')
                result.update(values=values, objective=objective)
            elif kind == 'statistics':
                for api_key, label in (('flatTime', 'flatten_seconds'), ('solveTime', 'solve_seconds')):
                    duration = event['statistics'].get(api_key)
                    if type(duration) in (float, int) and math.isfinite(duration) and duration >= 0:
                        result[label] = duration
                if 'method' in event['statistics']:
                    result['method'] = event['statistics']['method']
                bound = event['statistics'].get('objectiveBound')
                if type(bound) is int or type(bound) is float and math.isfinite(bound):
                    result['bound'] = bound
            elif kind == 'status':
                last_status = event['status']
            elif kind == 'error':
                errors.append(str(event.get('message') or event.get('what') or event))
    return last_status, errors


def solve(directory: Path, *, minizinc: str, solver: str, seconds: float, workers: int,
          deadline=None) -> dict:
    """Solve model.mzn + instance.dzn. The run directory holds the original transcript and FlatZinc."""
    directory = Path(directory).resolve()
    result = dict(status='ERROR', values=None, objective=None, seconds=0.0, bound=None,
                  diagnostic='', solver_id=None, solver_version=None, method=None)
    if not math.isfinite(seconds) or seconds <= 0 or type(workers) is not int or workers <= 0:
        result['diagnostic'] = 'Time limit and worker count must be positive'
        return result
    binary = os.fspath(minizinc)
    if os.path.dirname(binary):
        binary = str(Path(binary).resolve())
    if deadline is not None and deadline <= time.monotonic():
        result.update(status='UNKNOWN', diagnostic='Wall time limit reached')
        return result
    try:
        probe_limit = 10 if deadline is None else min(10, max(0, deadline - time.monotonic()))
        config = _configuration(binary, solver, probe_limit)
        result.update(solver_id=config['id'], solver_version=config.get('version'))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        if isinstance(error, subprocess.TimeoutExpired) and deadline is not None and time.monotonic() >= deadline:
            result.update(status='UNKNOWN', diagnostic='Wall time limit reached during solver discovery')
        else:
            result['diagnostic'] = str(error)
        return result

    transcript = directory / 'solver.jsonl'
    stderr = directory / 'solver.stderr'
    flat = directory / 'model.fzn'
    if deadline is not None:
        seconds = min(seconds, deadline - time.monotonic())
        if seconds <= 0:
            result.update(status='UNKNOWN', diagnostic='Wall time limit reached during solver discovery')
            return result
    command = [binary, '--solver', config['id'], '--json-stream', '--output-mode', 'json',
               '--output-objective', '--statistics', '-i', '-p', str(workers), '--time-limit',
               str(math.ceil(seconds * 1000)), '--fzn', flat.name, 'model.mzn', 'instance.dzn']
    start = time.monotonic()
    timed_out = False
    try:
        flat.unlink(missing_ok=True)
        with transcript.open('wb') as output, stderr.open('wb') as error_output:
            with subprocess.Popen(command, cwd=directory, stdout=output, stderr=error_output,
                                  start_new_session=(os.name == 'posix')) as process:
                try:
                    # MiniZinc enforces the requested limit; allow its output processor to drain.
                    timeout = seconds + 2.0
                    if deadline is not None:
                        timeout = min(timeout, max(0, deadline - time.monotonic()))
                    process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    if os.name == 'posix':
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    else:
                        process.kill()
                    process.wait()
        status, errors = _read_events(transcript, result, timed_out)
        if errors:
            result['diagnostic'] = '\n'.join(errors)
        elif process.returncode and not timed_out:
            with stderr.open('rb') as stream:
                stream.seek(max(0, stderr.stat().st_size - 2048))
                detail = stream.read().decode(errors='replace').strip()
            result['diagnostic'] = detail or f'MiniZinc exited with code {process.returncode}'
        elif status == 'OPTIMAL_SOLUTION' and result['values'] is not None:
            result.update(status='OPTIMAL', bound=result['objective'])
        elif status == 'UNSATISFIABLE' and result['values'] is None:
            result['status'] = 'INFEASIBLE'
        elif status in (None, 'UNKNOWN', 'SATISFIED', 'ALL_SOLUTIONS'):
            result['status'] = 'FEASIBLE' if result['values'] is not None else 'UNKNOWN'
            if timed_out or status == 'UNKNOWN' or status is None:
                result['diagnostic'] = ('Wall time limit reached' if timed_out else
                                        'Search ended without a proof')
        else:
            result['diagnostic'] = f'Unexpected MiniZinc status or missing solution: {status!r}'
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        result['diagnostic'] = str(error)
    finally:
        result['seconds'] = round(time.monotonic() - start, 6)
    return result
