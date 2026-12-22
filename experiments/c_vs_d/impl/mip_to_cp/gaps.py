"""Common post-hoc gap observations. Solver stopping rules are kept separate."""
from fractions import Fraction


def gaps(primal, dual):
    """Use original MPS units. Do not divide by zero or use missing data as an optimum."""
    if primal is None or dual is None:
        return None, None
    try:
        p, d = Fraction(str(primal)), Fraction(str(dual))
        difference = abs(p - d)
        return float(difference), float(difference / max(1, abs(p)))
    except (ValueError, OverflowError, ZeroDivisionError):
        return None, None
