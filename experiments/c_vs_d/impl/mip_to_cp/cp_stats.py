"""MiniZinc and CP-SAT numerical counters from the public r2 runner."""
import math
import re


_CP = {'integers', 'booleans', 'branches', 'conflicts', 'propagations', 'integer_propagations',
       'restarts', 'lp_iterations', 'walltime', 'deterministic_time', 'gap_integral'}
_FLAT = {'flatIntVars': 'flat_int_vars', 'flatBoolVars': 'flat_bool_vars',
         'flatIntConstraints': 'flat_int_constraints', 'flatBoolConstraints': 'flat_bool_constraints',
         'flatTime': 'flatten_seconds', 'nSolutions': 'n_solutions'}
_REAL = {'walltime', 'deterministic_time', 'gap_integral', 'flatten_seconds'}
_INTEGER = re.compile(r"(?:[0-9]{1,20}|[0-9]{1,3}(?:'[0-9]{3}){1,6})")
_HEADER = re.compile(r'(Initial|Presolved) (?:optimization|satisfaction) model[ :]')


def _put(values, key, value):
    # Sentinel counts (-1), infinite bounds, missing data and zero are distinct.
    if type(value) is int and 0 <= value < 2**63:
        values[key] = value
    elif key in _REAL and type(value) is float and math.isfinite(value) and value >= 0:
        values[key] = value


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
