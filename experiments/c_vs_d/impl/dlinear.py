"""Read MiniZinc's linear FlatZinc-JSON subset and emit a free MPS for HiGHS.

No solver invocation. The only objective is the canonical integer cost of
the original x projection, in the same units as the DZN. FlatZinc constraints
are independent of that choice and must ALL be representable.
"""
from __future__ import annotations

from itertools import chain
import json
import math
from pathlib import Path
import re


class UnsupportedPrimitive(ValueError):
    """The numbered FlatZinc relation cannot be passed through to the MPS writer."""
    def __init__(self, name, number):
        self.primitive = name
        self.number = number
        super().__init__(f"Unsupported non-linear or non-MIP FlatZinc primitive {name!r} "
                         f"at constraint {number}.")


def _num(v, *, integer=False):
    if type(v) is int or (not integer and type(v) is float and math.isfinite(v)):
        if abs(v) < 10**15:
            return v
    raise ValueError(f"Unsafe or unsupported linear number: {v!r}")


def _array(arrays, arg):
    a = arrays[arg]["a"] if isinstance(arg, str) else arg
    if not isinstance(a, list):
        raise ValueError("Expected a FlatZinc array")
    return a


def _constant_x(path):
    # When every entry is fixed the entire x array can disappear from FZN.
    # Parse only a literal compiler-issued list, never evaluate OZN code.
    if path is not None:
        text = Path(path).read_text(encoding="utf-8")
        m = re.findall(r"(?m)^array\s*\[[^;\n]*\]\s+of\s+int\s*:\s*x\s*=\s*"
                       r"(\[\s*-?\d+(?:\s*,\s*-?\d+)*\s*\])\s*;", text)
        if len(m) == 1:
            return json.loads(m[0])
    raise ValueError("No recoverable x array. Keep the original x declaration with :: add_to_output")


def _domain(v):
    t = v["type"]
    if t not in ("int", "bool", "float"):
        raise ValueError(f"Unsupported variable type: {t}")
    if "domain" not in v:
        return [(0, 1)] if t == "bool" else [(None, None)]
    intervals = v["domain"]
    if not isinstance(intervals, list) or not intervals or (t != "int" and len(intervals) != 1):
        raise ValueError("Unsupported or empty variable domain")
    pairs = []
    for lo, hi in intervals:
        if t == "bool":
            lo, hi = (int(a) if type(a) is bool else a for a in (lo, hi))
            if lo not in (0, 1) or hi not in (0, 1):
                raise ValueError("Invalid Boolean domain")
        lo, hi = _num(lo, integer=t != "float"), _num(hi, integer=t != "float")
        if lo > hi or (pairs and lo <= pairs[-1][1]):
            raise ValueError("Malformed or unordered variable intervals")
        pairs.append((lo, hi))
    return pairs


def _relation(c, arrays, number):
    """Return a sense, RHS and a stream of (coefficient, variable or constant)."""
    name, args = c["id"], c["args"]
    if not isinstance(args, list):
        raise ValueError("Invalid FlatZinc arguments")
    if name in ("int_lin_le", "int_lin_eq", "int_lin_ge",
                "float_lin_le", "float_lin_eq", "float_lin_ge", "bool_lin_eq", "bool_lin_le"):
        coeffs, terms, rhs = args
        coeffs, terms = _array(arrays, coeffs), _array(arrays, terms)
        if len(coeffs) != len(terms):
            raise ValueError("Unequal array lengths in linear constraint")
        kind = {"le": "L", "eq": "E", "ge": "G"}[name[-2:]]
        if isinstance(rhs, str):
            return kind, 0, chain(zip(coeffs, terms), ((-1, rhs),))
        return kind, _num(rhs, integer=not name.startswith("float_")), zip(coeffs, terms)
    if name in ("bool2int", "int2float", "int_eq", "bool_eq", "float_eq", "int_le",
                "float_le", "bool_le", "int_lt", "bool_lt", "int_ge", "float_ge", "int_gt"):
        a, b = args
        op = name[-2:]
        kind = "L" if op in ("le", "lt") else "G" if op in ("ge", "gt") else "E"
        return kind, (-1 if op == "lt" else 1 if op == "gt" else 0), ((1, a), (-1, b))
    if name in ("int_plus", "float_plus"):
        a, b, z = args
        return "E", 0, ((1, a), (1, b), (-1, z))
    if name in ("int_times", "float_times"):
        a, b, z = args
        if isinstance(a, str):
            a, b = b, a
        if not isinstance(a, str):
            return "E", 0, ((_num(a), b), (-1, z))
    if name in ("bool_not", "bool_ne"):
        a, b = args
        return "E", 1, ((1, a), (1, b))
    if name == "bool_clause":
        pos, neg = args
        pos, neg = _array(arrays, pos), _array(arrays, neg)
        return "G", 1 - len(neg), [(1, a) for a in pos] + [(-1, b) for b in neg]
    raise UnsupportedPrimitive(name, number)


def _boolean_rows(c, arrays):
    """Linear hull of y = and(xs) or y = or(xs), including empty arrays."""
    name, args = c["id"], c["args"]
    if name.startswith("array_"):
        xs, target = args
        xs = _array(arrays, xs)
    else:
        a, b, target = args
        xs = [a, b]
    conjunction = name.endswith("_and")
    for x in xs:
        yield ("L" if conjunction else "G"), 0, ((1, target), (-1, x))
    yield ("G" if conjunction else "L"), (1 - len(xs) if conjunction else 0), chain(
        ((1, target),), ((-1, x) for x in xs))


def build(doc, model, outpath, *, ozn_path=None):
    """Write compiled.mps. Raise ValueError on missing projection or unsupported constructs."""
    outpath = Path(outpath)
    tmp = outpath.with_name(outpath.name + ".tmp")
    try:
        stats = _emit(doc, model, tmp, ozn_path)
        tmp.replace(outpath)
        return stats
    except (KeyError, TypeError, IndexError, ArithmeticError) as e:
        raise ValueError(f"Malformed or unsupported FlatZinc JSON: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)


def _emit(doc, model, tmp, ozn_path):
    if not isinstance(doc, dict) or doc.get("version") != "1.0":
        raise ValueError("Expected FlatZinc JSON version 1.0")
    variables, arrays, constraints = doc["variables"], doc["arrays"], doc["constraints"]
    if not isinstance(variables, dict) or not isinstance(arrays, dict) or not isinstance(constraints, list):
        raise ValueError("Missing FlatZinc variables, arrays or constraints")
    solve = doc["solve"]
    if solve["method"] != {"min": "minimize", "max": "maximize"}[model.sense]:
        raise ValueError("FlatZinc lost the original solve direction (possible compile-time inconsistency)")
    obj = solve["objective"]
    if isinstance(obj, str):
        if variables[obj]["type"] != "int":
            raise ValueError("Expected an integer objective")
    else:
        _num(obj, integer=True)
    data = model._data
    source_x = _array(arrays, "x") if "x" in arrays else _constant_x(ozn_path)
    if len(source_x) != len(model.names) or len(source_x) != len(data["cost"]):
        raise ValueError("Projection length differs from the original MPS")
    if not variables:
        raise ValueError("No columns available for HiGHS")
    # Use generated names only. A name from the input can never introduce
    # an MPS record, an accidental marker, whitespace or an ambiguous alias.
    index = {s: j for j, s in enumerate(variables)}
    bounds, multisegment = [], []
    for j, info in enumerate(variables.values()):
        d = _domain(info)
        bounds.append((info["type"] != "float", d[0][0], d[-1][1]))
        if len(d) > 1:
            multisegment.append((j, d))
    projection = []
    offset = _num(data["offset"], integer=True)
    costs = {}
    for entry, weight in zip(source_x, data["cost"]):
        weight = _num(weight, integer=True)
        if isinstance(entry, str):
            j = index[entry]
            if variables[entry]["type"] != "int":
                raise ValueError("x must be an integer projection")
            projection.append(f"V{j}")
            if weight:
                costs[j] = costs.get(j, 0) + weight
        else:
            projection.append(_num(entry, integer=True))
            offset += weight * entry
    _num(offset, integer=True)
    for cost in costs.values():
        _num(cost, integer=True)

    columns = [bytearray() for _ in bounds]
    rhs_lines = bytearray()
    rows = nnz = 0
    with tmp.open("wb") as out:
        out.write(f"NAME D\nOBJSENSE\n {model.sense.upper()}\nROWS\n N OBJ\n".encode())

        def add(kind, rhs, terms):
            nonlocal rows, nnz
            # Combine duplicate variables and aliases before the MPS writer.
            _num(rhs)
            rows += 1
            out.write(f" {kind} R{rows}\n".encode())
            if rhs:
                rhs_lines.extend(f"    RHS1 R{rows} {rhs}\n".encode())
            for j, value in terms.items():
                if value:
                    _num(value)
                    if abs(value) <= 1e-9:
                        raise ValueError("Nonzero coefficient at or below the HiGHS discard threshold")
                    columns[j].extend(f"    V{j} R{rows} {value}\n".encode())
                    nnz += 1

        def write_relation(kind, rhs, terms, integral):
            agg = {}
            for coef, x in terms:
                coef = _num(coef, integer=integral)
                if isinstance(x, str):
                    j = index[x]
                    agg[j] = agg.get(j, 0) + coef
                else:
                    rhs -= coef * (int(x) if type(x) is bool else _num(x, integer=integral))
            add(kind, rhs, agg)

        for number, constraint in enumerate(constraints, 1):
            op = constraint["id"]
            if op in ("array_bool_and", "array_bool_or", "bool_and", "bool_or"):
                for kind, rhs, terms in _boolean_rows(constraint, arrays):
                    write_relation(kind, rhs, terms, True)
            else:
                kind, rhs, terms = _relation(constraint, arrays, number)
                write_relation(kind, rhs, terms, not op.startswith("float_") and op != "int2float")
        # A finite union of integer intervals requires a selector per interval.
        # Do not replace the union by only its convex hull.
        for j, d in multisegment:
            start = len(bounds)
            bounds.extend([(True, 0, 1)] * len(d))
            columns.extend(bytearray() for _ in d)
            add("E", 1, {start + k: 1 for k in range(len(d))})
            for side, kind in enumerate(("G", "L")):
                terms = {start + k: -pair[side] for k, pair in enumerate(d)}
                terms[j] = 1
                add(kind, 0, terms)

        out.write(b"COLUMNS\n")
        integer = False
        marker = 0
        for j, (is_int, lo, hi) in enumerate(bounds):
            if integer != is_int:
                flag = "INTORG" if is_int else "INTEND"
                out.write(f"    M{marker} 'MARKER' '{flag}'\n".encode())
                marker += 1
                integer = is_int
            weight = costs.get(j, 0)
            if weight or not columns[j]:
                out.write(f"    V{j} OBJ {weight}\n".encode())
            out.write(columns[j])
        if integer:
            out.write(f"    M{marker} 'MARKER' 'INTEND'\n".encode())
        out.write(b"RHS\n")
        if offset:
            out.write(f"    RHS1 OBJ {-offset}\n".encode())
        out.write(rhs_lines)
        out.write(b"BOUNDS\n")
        for j, (is_int, lo, hi) in enumerate(bounds):
            if lo is None and hi is None:
                out.write(f" FR B V{j}\n".encode())
            elif is_int and (lo, hi) == (0, 1):
                out.write(f" BV B V{j}\n".encode())
            elif lo == hi:
                out.write(f" FX B V{j} {lo}\n".encode())
            else:
                out.write(f" LO B V{j} {lo}\n UP B V{j} {hi}\n".encode())
        out.write(b"ENDATA\n")
    return dict(projection=projection, ncols=len(bounds), nrows=rows, nnz=nnz,
                n_flat_constraints=len(constraints),
                n_integer=sum(v[0] for v in bounds), n_interval_selectors=len(bounds)-len(variables),
                objective_offset=offset, objective_source="canonical_dzn_projection")
