"""Optional numeric diagnostics. Never infer primal or dual results from a log."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import stat


_HIGHS = {'mip_node_count', 'simplex_iteration_count', 'mip_gap', 'primal_dual_integral',
          'max_integrality_violation', 'max_primal_infeasibility'}
_CP = {'integers', 'booleans', 'branches', 'conflicts', 'propagations', 'integer_propagations',
       'restarts', 'lp_iterations', 'walltime', 'deterministic_time', 'gap_integral'}
_FLAT = {'flatIntVars': 'flat_int_vars', 'flatBoolVars': 'flat_bool_vars',
         'flatIntConstraints': 'flat_int_constraints', 'flatBoolConstraints': 'flat_bool_constraints',
         'flatTime': 'flatten_seconds', 'nSolutions': 'n_solutions'}
_REAL = {'mip_gap', 'primal_dual_integral', 'max_integrality_violation', 'max_primal_infeasibility',
         'highs_runtime_seconds', 'walltime', 'deterministic_time', 'gap_integral', 'flatten_seconds'}
_KEYS = _HIGHS | _CP | set(_FLAT.values()) | {'highs_runtime_seconds', 'initial_variables',
                                              'presolved_variables'}
_INTEGER = re.compile(r"(?:[0-9]{1,20}|[0-9]{1,3}(?:'[0-9]{3}){1,6})")
_HEADER = re.compile(r'(Initial|Presolved) (?:optimization|satisfaction) model[ :]')
_WINDOW = 128 * 1024


def _put(values, key, value):
    # Sentinel counts (-1), infinite bounds, missing data and zero are distinct.
    if type(value) is int and 0 <= value < 2**63:
        values[key] = value
    elif key in _REAL and type(value) is float and math.isfinite(value) and value >= 0:
        values[key] = value


def highs_stats(info, solver):
    """Collect the public HiGHS info after the benchmark clock has stopped."""
    values = {}
    if info.valid:
        for key in sorted(_HIGHS):
            _put(values, key, getattr(info, key, None))
    runtime = getattr(solver, 'getRunTime', None)
    if callable(runtime):
        try:
            _put(values, 'highs_runtime_seconds', runtime())
        except (ValueError, RuntimeError, TypeError):
            pass
    return values


class CPStats:
    """Read the same CP-SAT diagnostics from native logs and MiniZinc comment events."""

    def __init__(self):
        self.values = {}
        self._variables = None
        self._summary = False

    def event(self, event):
        if not isinstance(event, dict):
            return
        if event.get('type') == 'statistics' and isinstance(event.get('statistics'), dict):
            # Do not map intermediate MiniZinc failures or propagations to CP-SAT
            # counters. They may belong to a subsolver or include integer propagations.
            for name, key in _FLAT.items():
                _put(self.values, key, event['statistics'].get(name))
        elif event.get('type') == 'comment' and isinstance(event.get('comment'), str):
            for line in event['comment'].splitlines():
                self.line(line.strip().removeprefix('%%').strip())

    def line(self, line):
        if line == 'CpSolverResponse summary:':
            self._summary = True
            self._variables = None
            for name in _CP:
                self.values.pop(name, None)
            return
        if self._variables:
            if line.startswith('#Variables:'):
                count = line.partition(':')[2].strip().partition(' ')[0]
                if _INTEGER.fullmatch(count):
                    _put(self.values, self._variables, int(count.replace("'", "")))
            self._variables = None
        header = _HEADER.match(line)
        if header:
            self._variables = header[1].lower() + '_variables'
            self._summary = False
        if not self._summary:
            return
        name, sep, number = line.partition(':')
        if not sep:
            self._summary = False
            return
        number = number.strip()
        if name not in _CP or len(number) > 64:
            return
        if _INTEGER.fullmatch(number):
            _put(self.values, name, int(number.replace("'", "")))
        elif name in _REAL:
            try:
                _put(self.values, name, float(number))
            except ValueError:
                pass


def _log_windows(path):
    """Read only complete lines near the model header and the final response."""
    # The caller selects a trusted case directory. Never follow a symlink in
    # an archived group, including the log file itself, or block on a FIFO.
    if path.resolve(strict=True) != path.absolute() or not stat.S_ISREG(path.lstat().st_mode):
        return
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            return
        size = info.st_size
        if size <= 2 * _WINDOW:
            yield stream.read(size)
        else:
            yield stream.read(_WINDOW).rpartition(b'\n')[0]
            stream.seek(size - _WINDOW)
            yield stream.read(_WINDOW).partition(b'\n')[2]


def solver_stats(run: dict, directory: Path | None = None) -> dict:
    """Return published counters or recover them on demand for a legacy CP run.

    The caller supplies the validated solver directory. Paths from report content
    are never followed. Missing counters stay absent, including old HiGHS runs.
    """
    recorded = run.get('solver_stats')
    values = {}
    if isinstance(recorded, dict):
        for key in sorted(_KEYS):
            _put(values, key, recorded.get(key))
        return values
    if run.get('backend') == 'HiGHS':
        return {}
    _put(values, 'flatten_seconds', run.get('flatten_seconds'))
    if directory is None:
        return values
    folder = Path(directory)
    native = (run.get('backend') == 'OR-Tools ModelBuilder/SAT'
              or run.get('numeric_mode') == 'ortools_mip_scaling' or folder.name == 'B-native')
    try:
        for window in _log_windows(folder / ('solver.log' if native else 'solver.jsonl')):
            parser = CPStats()
            for line in window.splitlines():
                if native:
                    parser.line(line.decode('utf-8', errors='replace').strip())
                elif len(line) <= 16 * 1024:
                    try:
                        parser.event(json.loads(line))
                    except (ValueError, RecursionError):
                        continue
            values.update(parser.values)
    except (OSError, RuntimeError, ValueError):
        pass
    return values
