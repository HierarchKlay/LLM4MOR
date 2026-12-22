"""Numeric diagnostics collected after the HiGHS clock stops."""
import math

_HIGHS = {'mip_node_count', 'simplex_iteration_count', 'mip_gap', 'primal_dual_integral',
          'max_integrality_violation', 'max_primal_infeasibility'}
_REAL = {"mip_gap", "primal_dual_integral", "max_integrality_violation",
         "max_primal_infeasibility", "highs_runtime_seconds"}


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
