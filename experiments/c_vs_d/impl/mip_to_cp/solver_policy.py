"""Shared adapter rules. Keep engine termination separate from benchmark claims."""

LOG_LEVELS = ('standard', 'detail', 'debug')


def configure_run(result, rel_gap, log_level):
    """Validate before any subprocess, native solver or filesystem operation."""
    if type(rel_gap) not in (int, float) or not 0 <= rel_gap <= 1:
        result['diagnostic'] = 'Relative gap must be a finite fraction between 0 and 1'
        return False
    if log_level not in LOG_LEVELS:
        result['diagnostic'] = 'Log level must be standard, detail or debug'
        return False
    result.update(log_level=log_level, gap_limited=False)
    return True


def check_optimality(result, rel_gap):
    """Solvers may call tolerance termination OPTIMAL. Require matching endpoints.

    For positive tolerance, neither the engine status alone, nor a missing
    bound, nor a numerically 'close' pair of different values proves equality.
    The raw status, incumbent and bound are always retained for diagnosis.
    """
    if rel_gap <= 0 or result.get('status') != 'OPTIMAL':
        return
    if result.get('bound') is not None and result['bound'] == result.get('objective'):
        return
    result.update(status='FEASIBLE', gap_limited=True,
                  diagnostic='Solver reported optimality under a positive gap limit. '
                             'No matching objective bound was established.')
    result.pop('proof_seconds', None)
