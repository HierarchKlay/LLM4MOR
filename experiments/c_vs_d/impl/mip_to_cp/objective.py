"""Exact fallback for objectives that overflow the ordinary integer DZN encoding."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import math


@dataclass(frozen=True)
class Radix:
    original_base: int
    solver_base: int
    tail_gcd: int
    tail_lower: int

    def expand(self, value):
        high = (value - self.tail_lower) // self.solver_base
        low = value - high * self.solver_base
        return self.original_base * high + self.tail_gcd * low

    def compress(self, value):
        high = (value - self.tail_lower * self.tail_gcd) // self.original_base
        low = value - high * self.original_base
        return self.solver_base * high + Fraction(low) / self.tail_gcd


@dataclass(frozen=True)
class Reduction:
    scale: Fraction
    shift: Fraction
    folded_columns: int
    equality_updates: int
    radix: Radix | None = None

    def encode(self, original):
        value = (original - self.shift) * self.scale
        return self.radix.compress(value) if self.radix else value

    def decode(self, value, *, bound_sense=None):
        scaled = Fraction(str(value))
        if self.radix:
            if bound_sense is not None:
                # Extend the integer mapping outwards. These may be weaker
                # bounds but never exclude feasible objectives.
                scaled = math.floor(scaled) if bound_sense == 'min' else math.ceil(scaled)
            elif scaled.denominator != 1:
                raise ValueError('Expected an integral compressed incumbent')
            scaled = self.radix.expand(scaled)
        return scaled / self.scale + self.shift

    def metadata(self):
        info = dict(mode='radix' if self.radix else 'affine', shift=str(self.shift),
                    folded_columns=self.folded_columns, equality_updates=self.equality_updates)
        if self.radix:
            # JSON consumers must not silently round 16+ digit integers.
            info['radix'] = {name: str(value) for name, value in vars(self.radix).items()}
        return info


def _magnitude(cost, bounds):
    return sum(abs(a) * max(abs(lo), abs(hi)) for a, (lo, hi) in zip(cost, bounds) if a)


def _affine(weights, center, magnitude, scale, limit, folded, updates):
    """Use one positive common divisor. Keep the constant when it also fits."""
    common = math.gcd(*weights) or scale
    if magnitude > limit * common:
        return None
    divisor = math.gcd(common, center)
    if magnitude + abs(center) <= divisor * limit:
        offset, shift = center // divisor, Fraction(0)
    else:
        divisor, offset, shift = common, 0, Fraction(center, scale)
    return ([a // divisor for a in weights], offset,
            Reduction(Fraction(scale, divisor), shift, folded, updates))


def _remove_equalities(data, bounds, rows, weights, center):
    """Subtract integer multiples of true equalities when this reduces box magnitude.

    On a row a*x=b the weighted median of c_j/a_j minimizes the sum of
    |c_j-t*a_j| max(|lb_j|,|ub_j|). Test the closest integer on each side.
    One deterministic pass avoids iterating on large or nearly parallel rows.
    """
    updates = 0
    for i, row in enumerate(rows):
        if row.lower is None or row.lower != row.upper:
            continue
        rhs = data['row_lo'][i]
        variables = []
        for k in range(data['row_start'][i]-1, data['row_start'][i+1]-1):
            j, a = data['col'][k]-1, data['coef'][k]
            lo, hi = bounds[j]
            if lo == hi:
                rhs -= a * lo
            else:
                variables.append((j, a, max(abs(lo), abs(hi))))
        if not any(weights[j] for j, _, _ in variables):
            continue
        ratios = sorted((Fraction(weights[j], a), abs(a)*size) for j, a, size in variables)
        total = sum(w for _, w in ratios)
        cumulative = 0
        for pivot, weight in ratios:
            cumulative += weight
            if 2*cumulative >= total:
                break

        def magnitude(t):
            return sum(abs(weights[j] - t*a)*size for j, a, size in variables)

        best = min((0, math.floor(pivot), math.ceil(pivot)), key=magnitude)
        if best:
            for j, a, _ in variables:
                weights[j] -= best*a
            center += best*rhs
            updates += 1
    return center, updates


def _pack(weights, bounds, center, scale, limit, folded, updates):
    """Replace a provably dominant radix by the exact range of its low digit.

    Write the integer objective without its constant as D*H + g*L, where
    L is integer in [lo,hi]. If D > g*(hi-lo), order including ties is
    lexicographic in (H,L) for every assignment. B=hi-lo+1 gives a smaller
    encoding B*H+L. No assumption about independence or feasibility is needed.
    """
    largest = max(map(abs, weights), default=0)
    if not largest:
        return None
    # The input coefficients are decimal. Include a non-decimal candidate
    # for large shared leading terms, then try descending powers of ten.
    # Bound the number of full vector scans even for extreme exponents.
    common = math.gcd(*weights)
    count = max(2, min(32, 2_000_000 // len(weights)))
    bases = [largest]
    # A GCD that includes factors other than 2 or 5 can destroy the
    # decimal boundary. Try the radix before and after GCD cancellation.
    for unit in (1, common):
        digits = len(str(largest // unit))
        bases.extend(unit * 10**k for k in range(digits, max(0, digits-count), -1))
    for base in dict.fromkeys(bases):
        if base < 2:
            continue
        high = [(a + base//2) // base for a in weights]
        tail = [a - base*h for a, h in zip(weights, high)]
        gcd = math.gcd(*tail)
        if not gcd:
            continue
        lower = upper = 0
        for t, (lo, hi) in zip(tail, bounds):
            lower += t * (lo if t > 0 else hi)
            upper += t * (hi if t > 0 else lo)
            if upper - lower >= base:
                break
        if upper - lower >= base:
            continue
        width = (upper - lower) // gcd + 1
        cost = [h*width + t//gcd for h, t in zip(high, tail)]
        if _magnitude(cost, bounds) <= limit:
            radix = Radix(base, width, gcd, lower // gcd)
            return cost, 0, Reduction(Fraction(scale), Fraction(center, scale),
                                      folded, updates, radix)
    return None


def reduce_objective(data, bounds, rows, weights, center, scale, limit):
    """Only called after the legacy encoding failed. Receives a private weight list."""
    folded = 0
    for j, (lo, hi) in enumerate(bounds):
        if lo == hi and weights[j]:
            center += weights[j] * lo
            weights[j] = 0
            folded += 1
    magnitude = _magnitude(weights, bounds)
    result = _affine(weights, center, magnitude, scale, limit, folded, 0)
    if result:
        return result
    # Try the original cost vector too if equality subtraction removes a
    # dominant digit and leaves a harder-to-encode collection of residues.
    before = weights.copy()
    adjusted, updates = _remove_equalities(data, bounds, rows, weights, center)
    if updates:
        result = _affine(weights, adjusted, _magnitude(weights, bounds), scale, limit, folded, updates)
        if result:
            return result
    result = _pack(before, bounds, center, scale, limit, folded, 0)
    if not result and updates:
        result = _pack(weights, bounds, adjusted, scale, limit, folded, updates)
    return result
