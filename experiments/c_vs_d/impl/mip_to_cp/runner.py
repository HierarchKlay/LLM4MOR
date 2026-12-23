"""Run an emitted MiniZinc model with the installed OR-Tools CP-SAT backend."""

from bisect import bisect_left
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time

from .cp_stats import CPStats
from .solver_policy import check_optimality, configure_run


_CP_SAT_IDS = ('cp-sat', 'com.google.or-tools', 'org.google.or-tools',
               'com.google.ortools', 'org.google.ortools', 'com.google.ortools.sat')
_ALIASES = {'default', 'ortools', 'or-tools', 'ortools-cp-sat', 'or-tools-cp-sat',
            'fzn-cp-sat', *_CP_SAT_IDS}


def _env():
    """Only the pinned toolchain and locale reach the external compiler and solver."""
    return {k:v for k,v in os.environ.items() if k in (
        'PATH', 'LANG', 'LC_ALL', 'MZN_STDLIB_DIR', 'TMPDIR', 'LD_LIBRARY_PATH',
        'OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS')}


def _configuration(binary, requested, timeout):
    name = requested.lower()
    if name not in _ALIASES:
        raise ValueError(f'Expected an OR-Tools CP-SAT solver, got {requested!r}')
    command = [binary, '--solvers-json']
    probe = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=True,
                           stdin=subprocess.DEVNULL, env=_env())
    configs = json.loads(probe.stdout)
    for candidate in dict.fromkeys((name, *_CP_SAT_IDS)):
        for config in configs:
            if config['id'].lower() != candidate or candidate not in _CP_SAT_IDS:
                continue
            solver_name = ''.join(c for c in config['name'].lower() if c.isalnum())
            if 'ortools' in solver_name or 'cpsat' in solver_name:
                # The offline bundle ships MiniZinc and fzn-cp-sat side by side.
                executable = Path(config['extraInfo']['executable']).resolve()
                if (config.get('version') != '9.15' or not os.access(executable, os.X_OK)
                        or executable != Path(binary).with_name('fzn-cp-sat').resolve()):
                    raise ValueError('Expected the bundled fzn-cp-sat 9.15 executable')
                return config
    raise ValueError('No installed OR-Tools CP-SAT MiniZinc configuration found')


@lru_cache(maxsize=16)
def _driver_version(binary, timeout):
    try:
        version = subprocess.run([binary, '--version'], capture_output=True, text=True,
                                 timeout=timeout, check=True, stdin=subprocess.DEVNULL, env=_env())
        return version.stdout.splitlines()[0] if version.stdout else None
    except (OSError, subprocess.SubprocessError):
        return None


def _can_interrupt(version):
    """Request graceful solver shutdown only on known MiniZinc versions."""
    match = re.search(r'\bversion\s+(\d+)\.(\d+)', version or '', re.IGNORECASE)
    return os.name == 'posix' and match is not None and tuple(map(int, match.groups())) >= (2, 11)


def _log_event(log, event):
    """Render a readable transcript without duplicating large x vectors."""
    kind = event['type']
    if kind == 'comment':
        for line in event.get('comment', '').splitlines():
            print(line.removeprefix('%% '), file=log)
    elif kind == 'solution':
        objective = event.get('output', {}).get('json', {}).get('_objective')
        print(f"[MiniZinc solution] time_ms={event.get('time')} objective={objective}", file=log)
    else:
        print('[MiniZinc]', json.dumps(event, ensure_ascii=False), file=log)


def _read_events(path, result, timed_out, file_observations=(), log=None):
    """MiniZinc timestamps include flattening. Never substitute the backend search clock."""
    counters = CPStats()
    result['solver_stats'] = counters.values
    last_status = None
    errors = []
    progress = result['progress']
    last_solution_event = None
    solutions = 0
    reported_count = None
    previous_timestamp = 0
    end_offset = 0
    complete = True
    summary = False
    summary_bound = None
    pending_bound = None
    with path.open('rb') as stream:
        for line in stream:
            end_offset += len(line)
            try:
                event = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                if timed_out and not line.endswith(b'\n'):
                    complete = False
                    break
                raise
            kind = event['type']
            if log is not None:
                _log_event(log, event)
            counters.event(event)
            milliseconds = event.get('time')
            timestamp = milliseconds / 1000 if type(milliseconds) is int and milliseconds >= 0 else None
            if timestamp is not None:
                if timestamp < previous_timestamp:
                    timestamp = None
                else:
                    previous_timestamp = timestamp
            if kind == 'solution':
                payload = event['output']['json']
                values = payload.get('x')
                objective = payload.get('_objective')
                if not isinstance(values, list) or any(type(v) is not int for v in values):
                    raise ValueError('Expected an integer solution array named x in MiniZinc JSON')
                if type(objective) is not int:
                    raise ValueError('Expected an exact integer _objective in MiniZinc JSON')
                result.update(values=values, objective=objective)
                if pending_bound is not None and result['bound'] is None:
                    result.update(bound=pending_bound, bound_source='MiniZinc objectiveBound')
                pending_bound = None
                if solutions == 0:
                    result['first_solution_seconds'] = timestamp
                solutions += 1
                last_solution_event = None
                if timestamp is None:
                    complete = False
                else:
                    last_solution_event = {'seconds': timestamp, 'objective': objective}
                    if result['bound'] is not None:
                        last_solution_event['bound'] = result['bound']
                    progress.append(last_solution_event)
            elif kind == 'statistics':
                stats = event['statistics']
                for key, label in (('flatTime', 'flatten_seconds'), ('solveTime', 'solve_seconds')):
                    duration = stats.get(key)
                    if type(duration) in (float, int) and math.isfinite(duration) and duration >= 0:
                        result[label] = duration
                if 'method' in stats:
                    result['method'] = stats['method']
                if 'nSolutions' in stats:
                    reported_count = stats['nSolutions']
                bound = stats.get('objectiveBound')
                # FZN's statistics stream can round to six significant digits.
                # A large rounded endpoint could turn an open gap into a tie.
                if (summary_bound is None and type(bound) in (int, float)
                        and abs(bound) < 1_000_000 and int(bound) == bound):
                    # With no assignment UNKNOWN can report default zeros.
                    # A genuine solution's statistics may precede its vector.
                    if solutions:
                        result.update(bound=int(bound), bound_source='MiniZinc objectiveBound')
                    else:
                        pending_bound = int(bound)
            elif kind == 'comment':
                # Preserve the backend's actual portfolio and presolve overrides, which
                # depend on its version and worker count. The complete raw log is saved.
                comment = event.get('comment', '').strip().removeprefix('%% ').strip()
                if comment.startswith('Parameters: '):
                    result['backend_parameters'] = comment.removeprefix('Parameters: ')
                    workers = re.search(r'\bnum_(?:search_)?workers:\s*(\d+)\b', comment)
                    if workers:
                        result['backend_num_workers'] = int(workers[1])
                if comment.startswith('Relative gap limit of ') and comment.endswith(' reached.'):
                    result['relative_gap_stop_reported'] = True
                if comment == 'CpSolverResponse summary:':
                    summary = True
                elif summary and comment.startswith('status: '):
                    result['backend_status'] = comment.removeprefix('status: ')
                elif summary and comment.startswith('best_bound: '):
                    # CP-SAT prints this field with 16 significant digits. Only
                    # accept exact integer endpoints inside double's safe range.
                    # An UNKNOWN summary may have default-valued objective fields.
                    number = comment.removeprefix('best_bound: ')
                    if (result.get('backend_status') in ('FEASIBLE', 'OPTIMAL')
                            and re.fullmatch(r'-?\d{1,16}', number) and abs(int(number)) < 2**53):
                        result['bound'] = summary_bound = int(number)
                        result['bound_source'] = 'CP-SAT best_bound'
                    summary = False
                # UNKNOWN can have zero solutions and no structured bound. Use only
                # small, exact integer domain endpoints from explicit CP-SAT updates.
                # Do not interpret rounded/scientific progress text or objective=...
                # in a response summary as a solution or as a proof.
                if comment.startswith('#Bound'):
                    match = re.search(r'next:\[(-?\d{1,20}),(-?\d{1,20})\]', comment)
                    if match and result['method'] in ('minimize', 'maximize'):
                        bound = int(match.group(1 if result['method'] == 'minimize' else 2))
                        if abs(bound) < 1_000_000 and bound != result['bound']:
                            # #Bound's own time starts inside CP-SAT. The first observed
                            # file length covering this complete line is an upper bound
                            # for its availability on the adapter wall clock.
                            index = bisect_left(file_observations, (end_offset,))
                            if index < len(file_observations):
                                progress.append({'seconds': file_observations[index][1], 'bound': bound})
                            result['bound'] = bound
                            result['bound_source'] = 'CP-SAT #Bound'
            elif kind == 'status':
                last_status = event['status']
                if last_status in ('OPTIMAL_SOLUTION', 'UNSATISFIABLE') and timestamp is not None:
                    result['proof_seconds'] = timestamp
                if timestamp is not None and result['bound'] is not None:
                    progress.append({'seconds': timestamp, 'bound': result['bound']})
            elif kind == 'error':
                location = event.get('location') or {}
                position = ''
                if Path(location.get('filename') or '').name == 'model.mzn':
                    position = f"model.mzn:{location.get('firstLine')}.{location.get('firstColumn')} "
                errors.append(position + str(event.get('message') or event.get('what') or event))
    if last_solution_event is not None:
        last_solution_event['final_incumbent'] = True
    progress.sort(key=lambda event: event['seconds'])
    result['progress_complete'] = (complete and not timed_out and not errors
                                   and (last_status is not None or reported_count is not None)
                                   and (reported_count is None or reported_count == solutions))
    return last_status, errors


def solve(directory: Path, *, minizinc: str, solver: str, seconds: float, workers: int,
          seed: int = 0, cp_search: str = 'free', deadline=None,
          rel_gap: float = 0.0, log_level: str = 'detail') -> dict:
    """The primary clock covers the MiniZinc command, including flattening and search."""
    directory = Path(directory).resolve()
    result = dict(status='ERROR', values=None, objective=None, seconds=0.0, bound=None,
                  diagnostic='', solver_id=None, solver_version=None, method=None,
                  progress=[], progress_complete=False, first_solution_seconds=None, applied_options={})
    if not configure_run(result, rel_gap, log_level):
        return result
    if not math.isfinite(seconds) or seconds <= 0 or type(workers) is not int or workers <= 0:
        result['diagnostic'] = 'Time limit and worker count must be positive'
        return result
    if type(seed) is not int or not 0 <= seed <= 2147483647 or cp_search not in ('free', 'default'):
        result['diagnostic'] = 'Invalid CP-SAT seed or search mode'
        return result
    binary = os.fspath(minizinc)
    binary = shutil.which(binary) or binary
    if os.path.dirname(binary):
        binary = str(Path(binary).resolve())
    if deadline is not None and deadline <= time.monotonic():
        result.update(status='UNKNOWN', diagnostic='Wall time limit reached')
        return result
    try:
        probe_limit = 10 if deadline is None else min(10, max(0, deadline - time.monotonic()))
        config = _configuration(binary, solver, probe_limit)
        result.update(solver_id=config['id'], solver_version=config.get('version'),
                      solver_executable=config.get('extraInfo', {}).get('executable'))
        version_timeout = 1 if deadline is None else min(1, max(0, deadline - time.monotonic()))
        result['minizinc_version'] = _driver_version(binary, version_timeout)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        result['infrastructure_error'] = True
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
    limit_ms = math.ceil(seconds * 1000)
    # fzn-cp-sat merges this text proto into the actual SatParameters. Its -r
    # front-end switch alone does not propagate the seed in all backend versions.
    # In the bundled FlatZinc backend, -p alone can round small pools up to 8.
    params = (f'--params=random_seed:{seed},absolute_gap_limit:0,relative_gap_limit:{rel_gap},'
              f'log_search_progress:true,num_workers:{workers}')
    if log_level != 'standard':
        params += ',log_subsolver_statistics:true --fz_logging'
    if log_level == 'debug':
        params += ' --v=1'
    command = [binary, '--solver', config['extraInfo']['configFile'], '--json-stream', '--output-mode', 'json',
               '--output-objective', '--output-time', '--statistics', '-i', '-p', str(workers)]
    if cp_search == 'free':
        command.append('-f')
    if _can_interrupt(result['minizinc_version']):
        # Let CP-SAT flush its response summary on the driver's time limit.
        # The independent hard watchdog still bounds cleanup.
        command.append('--fzn-sigint')
    command.extend(['--fzn-flags', params, '--time-limit', str(limit_ms),
                    '--fzn', flat.name, 'model.mzn', 'instance.dzn'])
    result['command'] = command
    result['applied_options'] = dict(cp_search=cp_search, num_workers=workers, random_seed=seed,
                                     relative_gap_limit=rel_gap, absolute_gap_limit=0, time_limit_ms=limit_ms,
                                     log_search_progress=True, log_subsolver_statistics=log_level != 'standard',
                                     fz_logging=log_level != 'standard', v=int(log_level == 'debug'),
                                     fzn_sigint='--fzn-sigint' in command)
    result['progress_time_sources'] = {
        'solution_and_proof': 'MiniZinc --output-time, seconds including flattening',
        'bound': 'complete line observed in transcript, timestamped envelope, or end of command',
    }
    start = time.monotonic()
    timed_out = False
    try:
        flat.unlink(missing_ok=True)
        with transcript.open('wb') as output, stderr.open('wb') as error_output:
            with subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL, env=_env(),
                                  stdout=output, stderr=error_output,
                                  start_new_session=(os.name == 'posix')) as process:
                # Raw stdout goes straight to disk. Sampling only its byte length
                # timestamps untimed backend bounds without buffering assignments.
                observations = []
                watchdog = start + seconds + 2.0  # allow driver output to drain
                if deadline is not None:
                    watchdog = min(watchdog, deadline)
                while process.returncode is None:
                    try:
                        process.wait(timeout=max(0.0, min(0.1, watchdog - time.monotonic())))
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= watchdog:
                            timed_out = True
                            if os.name == 'posix':
                                try:
                                    os.killpg(process.pid, signal.SIGKILL)
                                except ProcessLookupError:
                                    pass
                            else:
                                process.kill()
                            process.wait()
                    size = os.fstat(output.fileno()).st_size
                    if size and (not observations or size > observations[-1][0]):
                        observations.append((size, time.monotonic() - start))
        # Stop before processing the retained transcript and verifying any assignment.
        result['seconds'] = time.monotonic() - start
        result['watchdog'] = timed_out
        result['returncode'] = process.returncode
        if process.returncode < 0 and not timed_out:
            result['infrastructure_error'] = True
        with (directory / 'cp-sat.log').open('w', encoding='utf-8') as log:
            result['solver_log'] = 'cp-sat.log'
            print('[argv]', json.dumps(command, ensure_ascii=False), file=log)
            status, errors = _read_events(transcript, result, timed_out, observations, log)
            print(f'[MiniZinc exit] returncode={process.returncode} watchdog={timed_out}', file=log)
        result['minizinc_status'] = status
        result['solver_status'] = status or result.get('backend_status')
        if errors:
            result['diagnostic'] = 'MiniZinc compilation failed: ' + '\n'.join(errors)
        elif process.returncode and not timed_out:
            with stderr.open('rb') as stream:
                stream.seek(max(0, stderr.stat().st_size - 2048))
                detail = stream.read().decode(errors='replace').strip()
            result['diagnostic'] = detail or f'MiniZinc exited with code {process.returncode}'
        elif status == 'OPTIMAL_SOLUTION' and result['values'] is not None:
            result['status'] = 'OPTIMAL'
            if not rel_gap:
                result.update(bound=result['objective'], bound_source='zero-gap optimum')
            check_optimality(result, rel_gap)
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
        if isinstance(error, (OSError, subprocess.SubprocessError)):
            result['infrastructure_error'] = True
    finally:
        if not result['seconds']:
            result['seconds'] = time.monotonic() - start
    actual = result.get('backend_num_workers')
    if actual is not None and actual != workers:
        result.update(status='ERROR', infrastructure_error=True,
                      diagnostic=f'CP-SAT reported {actual} workers but requested {workers}')
        result.pop('proof_seconds', None)
    if result.get('backend_status') == 'MODEL_INVALID':
        result.update(status='ERROR', diagnostic='CP-SAT rejected the generated model')
    if result['status'] == 'ERROR':
        result['progress_complete'] = False
    if result['bound'] is not None and (not result['progress'] or
            result['progress'][-1].get('bound') != result['bound']):
        # A final statistics record has no timestamp; the end of the command is
        # the conservative availability time for this bound.
        result['progress'].append({'seconds': result['seconds'], 'bound': result['bound']})
    return result
