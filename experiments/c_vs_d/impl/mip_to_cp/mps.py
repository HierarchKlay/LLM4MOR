"""Read bounded pure-integer linear MPS and emit a losslessly scaled MiniZinc model."""

from __future__ import annotations

import gzip
import math
import re
from collections import deque
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .objective import Reduction, reduce_objective


class UnsupportedModel(ValueError):
    """Input is invalid, ambiguous, or outside the supported MPS subset."""


# Below both FlatZinc CP-SAT's default fz_int_max (2**50) and int64 limits.
_LIMIT = 2**50 - 1
_DECIMAL = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD]([+-]?\d+))?$")


def _number(token):
    match = _DECIMAL.fullmatch(token)
    if not match or len(token) > 256 or abs(int(match[1] or 0)) > 256:
        raise UnsupportedModel(f"invalid or unsupported numeric literal {token!r}")
    return Fraction(token.replace("D", "E").replace("d", "e"))


def _safe(value, what):
    if abs(value) > _LIMIT:
        raise UnsupportedModel(f"{what} exceeds exact FlatZinc arithmetic limit {_LIMIT}")
    return value


@dataclass(frozen=True)
class Row:
    name: str
    lower: Fraction | None
    upper: Fraction | None
    terms: tuple[tuple[int, Fraction], ...]


def _families(names, row_start=None):
    """Heuristic prefixes for retrieval only. A prefix never certifies a row pattern."""
    groups = {}
    for ordinal, name in enumerate(names, 1):
        # Keep the '3' in c3(section,day), but group generated names like R001.
        stem = re.split(r"[\[(\{]", name, maxsplit=1)[0]
        if stem == name and name[-1].isdigit():
            stem = name.rstrip("0123456789_.-")
        prefix = (stem or name)[:60]
        group = groups.get(prefix)
        if group is None:
            # Bound memory even when every MPS identifier is unstructured.
            if len(groups) == 1024:
                continue
            group = groups[prefix] = dict(prefix=prefix, count=0, first_id=ordinal)
        group["count"] += 1
        group["last_id"] = ordinal
        if row_start is not None:
            terms = row_start[ordinal] - row_start[ordinal - 1]
            if terms:
                group.setdefault("example_id", ordinal)
            group["nonempty_count"] = group.get("nonempty_count", 0) + int(terms > 0)
    return sorted(groups.values(), key=lambda group: -group["count"])[:32]


def _spread(size, count):
    """At most count indices, including the endpoints of a nontrivial interval."""
    sample_size = min(size, count)
    return [j * (size - 1) // max(1, sample_size - 1) for j in range(sample_size)]


def _sample_indices(size, families):
    """Start with one representative per family and use spare slots across the matrix."""
    count = min(12, size)
    indices = [group.get("example_id", group["first_id"]) - 1 for group in families[:count]]
    for index in _spread(size, count):
        if len(indices) == count:
            break
        if index not in indices:
            indices.append(index)
    return indices


@dataclass(frozen=True)
class Model:
    names: list[str]
    sense: str
    bounds: list[tuple[int, int]]
    rows: list[Row]
    costs: list[Fraction]
    constant: Fraction
    objective_scale: int | Fraction
    _data: dict | None
    derived_bound_count: int = 0
    objective_reduction: Reduction | None = None

    def objective_metadata(self):
        if self.objective_reduction:
            return dict(objective_scale=str(self.objective_scale),
                        objective_reduction=self.objective_reduction.metadata())
        return dict(objective_scale=self.objective_scale)

    def solver_objective(self, original):
        if self.objective_reduction:
            return self.objective_reduction.encode(original)
        return original * self.objective_scale

    def minizinc_gap_limit(self, requested):
        # The relative error denominator is not invariant under a shift or
        # a rank encoding. Scaling down can also cross the unit floor.
        mapping = self.objective_reduction
        if mapping and (mapping.radix or mapping.shift or mapping.scale < 1):
            return 0.0
        return requested

    def verify(self, values: list[int]) -> Fraction:
        if len(values) != len(self.names):
            raise ValueError(f"expected {len(self.names)} original variables, got {len(values)}")
        for name, val, (lo, hi) in zip(self.names, values, self.bounds):
            if type(val) is not int or not lo <= val <= hi:
                raise ValueError(f"invalid integer value for {name}: {val!r}; bounds [{lo}, {hi}]")
        for row in self.rows:
            activity = sum((coef * values[j] for j, coef in row.terms), Fraction(0))
            if ((row.lower is not None and activity < row.lower) or
                    (row.upper is not None and activity > row.upper)):
                raise ValueError(f"original row {row.name} violated: activity {activity}")
        return self.constant + sum(c * v for c, v in zip(self.costs, values))

    def describe(self) -> dict:
        """Bounded structural summary with sparse examples in the canonical DZN units."""
        data = self._data
        if data is None:
            return dict(sense=self.sense, n_variables=len(self.names), n_constraints=len(self.rows),
                        n_nonzeros=sum(len(row.terms) for row in self.rows), n_binary=self.bounds.count((0, 1)),
                        derived_bound_count=self.derived_bound_count, objective_scale=1,
                        representation='original_mps')
        columns = _families(self.names)
        rows = _families((row.name for row in self.rows), data["row_start"])
        examples = []
        for i in _sample_indices(len(self.rows), rows):
            begin = data["row_start"][i] - 1
            end = data["row_start"][i + 1] - 1
            positions = [begin + j for j in _spread(end - begin, 6)]
            ids = [data["col"][k] for k in positions]
            examples.append(dict(index=i + 1, name=self.rows[i].name[:96], lower=data["row_lo"][i],
                                 upper=data["row_hi"][i], terms=end - begin, columns=ids,
                                 column_names=[self.names[j - 1][:48] for j in ids],
                                 coefficients=[data["coef"][k] for k in positions]))
        variables = [dict(index=j + 1, name=self.names[j][:96], lower=self.bounds[j][0],
                          upper=self.bounds[j][1], cost=data["cost"][j])
                     for j in _sample_indices(len(self.names), columns)]
        nonzeros = 0
        objective = []
        costs_seen = set()
        for j, cost in enumerate(data["cost"]):
            if cost:
                nonzeros += 1
                if len(objective) < 12 and cost not in costs_seen:
                    objective.append(dict(index=j + 1, name=self.names[j][:96], cost=cost))
                    costs_seen.add(cost)
        return dict(sense=self.sense, n_variables=len(self.names), n_constraints=len(self.rows),
                    n_nonzeros=data["nnz"], n_binary=self.bounds.count((0, 1)),
                    **self.objective_metadata(), derived_bound_count=self.derived_bound_count,
                    column_order="MPS COLUMNS first appearance, 1-based in MiniZinc",
                    family_coverage="Heuristic name prefixes, possibly noncontiguous. IDs are 1-based. "
                                    "Only selected families and terms are shown. Names may be shortened.",
                    row_families=rows, column_families=columns,
                    objective_nonzeros=nonzeros, objective_offset=data["offset"],
                    objective_examples=objective, variable_examples=variables, row_examples=examples)

    def write_linear(self, directory: Path) -> None:
        if self._data is None:
            raise ValueError("No MiniZinc data was requested for this MPS")
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        solve = "minimize" if self.sense == "min" else "maximize"
        (directory / "model.mzn").write_text(_MODEL + f"solve {solve} objective;\n", encoding="utf-8")
        with (directory / "instance.dzn").open("w", encoding="utf-8") as out:
            for name, value in self._data.items():
                print(f"{name} = {value};", file=out)


_MODEL = """int: n;
int: m;
int: nnz;
array[1..n] of int: lb;
array[1..n] of int: ub;
array[1..m+1] of int: row_start;
array[1..nnz] of int: col;
array[1..nnz] of int: coef;
array[1..m] of int: row_lo;
array[1..m] of int: row_hi;
array[1..n] of int: cost;
int: offset;

array[1..n] of var int: x :: add_to_output =
    [let { var lb[j]..ub[j]: v; } in v | j in 1..n];
constraint forall(i in 1..m)(
    let { var int: a = sum(k in row_start[i]..(row_start[i+1]-1))(coef[k] * x[col[k]]) }
    in row_lo[i] <= a /\\ a <= row_hi[i]
);
var int: objective = offset + sum(j in 1..n)(cost[j] * x[j]);
"""


def _scaled_data(bounds, rows, costs, constant):
    n = len(bounds)
    lb, ub = map(list, zip(*bounds))
    data = dict(n=n, m=len(rows), nnz=0, lb=lb, ub=ub, row_start=[1], col=[], coef=[],
                row_lo=[], row_hi=[])
    for row in rows:
        numbers = [v for _, v in row.terms] + [x for x in (row.lower, row.upper) if x is not None]
        scale = math.lcm(*(a.denominator for a in numbers))
        common = math.gcd(*(int(a * scale) for a in numbers)) or 1
        low_activity = high_activity = magnitude = 0
        for j, coef in row.terms:
            a = _safe(int(coef * scale) // common, f"coefficient in row {row.name}")
            ends = (a * lb[j], a * ub[j])
            low_activity += min(ends)
            high_activity += max(ends)
            magnitude += max(map(abs, ends))
            data["col"].append(j + 1)
            data["coef"].append(a)
        _safe(magnitude, f"activity in row {row.name}")
        lo = low_activity if row.lower is None else int(row.lower * scale) // common
        hi = high_activity if row.upper is None else int(row.upper * scale) // common
        data["row_lo"].append(_safe(lo, f"lower bound of {row.name}"))
        data["row_hi"].append(_safe(hi, f"upper bound of {row.name}"))
        data["row_start"].append(len(data["col"]) + 1)
    scale = math.lcm(constant.denominator, *(a.denominator for a in costs))
    data["nnz"] = len(data["col"])
    weights = [int(c * scale) for c in costs]
    center = int(constant * scale)
    peak = max(map(abs, weights), default=0)
    magnitude = abs(center) + sum(abs(c) * max(abs(lo), abs(hi))
                                  for c, (lo, hi) in zip(weights, bounds))
    mapping = None
    if max(peak, magnitude) > _LIMIT:
        # Preserve the DZN and its hash on every previously supported input.
        result = reduce_objective(data, bounds, rows, weights, center, scale, _LIMIT)
        if not result:
            what = 'coefficient' if peak > _LIMIT else 'activity'
            raise UnsupportedModel(
                f'objective {what} exceeds exact FlatZinc arithmetic limit {_LIMIT} '
                f'(scale={scale}, max_abs_cost={peak}, activity={magnitude}). '
                '精确约分、固定列消元、等式消元和高低位压缩均未找到安全表示，未对目标舍入。')
        weights, center, mapping = result
        scale = mapping.scale
        _safe(max(map(abs, weights), default=0), "reduced objective coefficient")
        _safe(abs(center) + sum(abs(c) * max(abs(lo), abs(hi))
                                for c, (lo, hi) in zip(weights, bounds)), "reduced objective activity")
    data["cost"], data["offset"] = weights, center
    return scale, data, mapping


def _row_limits(kind, rhs, span):
    if kind == "L":
        return (None if span is None else rhs - abs(span)), rhs
    if kind == "G":
        return rhs, (None if span is None else rhs + abs(span))
    return min(rhs, rhs + (span or 0)), max(rhs, rhs + (span or 0))


def _domain(name, marked, records):
    if not (marked or any(t in {"BV", "LI", "UI"} for t, _ in records)):
        raise UnsupportedModel(f"continuous variable {name}")
    if not records or records == [("BV", None)]:
        return 0, 1
    if any(t == "BV" for t, _ in records):
        raise UnsupportedModel(f"BV combined with other bounds for {name}")
    # With an explicit bound record the marker's implicit binary bounds no longer apply.
    lo, hi = 0, None
    seen = set()
    for kind, value in records:
        sides = {"FX": "lu", "FR": "lu", "LO": "l", "LI": "l", "MI": "l",
                 "UP": "u", "UI": "u", "PL": "u"}[kind]
        if seen.intersection(sides):
            raise UnsupportedModel(f"repeated bound for {name}")
        seen.update(sides)
        if "l" in sides:
            lo = math.ceil(value) if value is not None else None
        if "u" in sides:
            hi = math.floor(value) if value is not None else None
    if hi is not None and hi < 0 and "l" not in seen:
        raise UnsupportedModel(f"negative upper bound without explicit lower bound for {name}")
    return lo, hi


def _row_projections(row, bounds):
    """Project each row side onto one integer variable, with no infinity arithmetic."""
    for upper, rhs in ((True, row.upper), (False, row.lower)):
        if rhs is None:
            continue
        # For <= use the minimum achievable contribution of the other terms.
        # For >= use the maximum. One infinite contribution can be removed
        # only when projecting onto that same variable. Two block the side.
        activity = 0
        unknown = None
        for j, a in row.terms:
            lo, hi = bounds[j]
            end = lo if (a > 0) == upper else hi
            if end is not None:
                activity += a * end
            elif unknown is None:
                unknown = (j, a)
            else:
                break
        else:
            # Each column occurs at most once. On this side we only tighten
            # the endpoint opposite the one used to compute the activity.
            for j, a in row.terms if unknown is None else (unknown,):
                side = 1 if (a > 0) == upper else 0
                end = bounds[j][1 - side]
                other = activity if end is None else activity - a * end
                value = Fraction(rhs - other) / a
                yield j, side, math.floor(value) if side else math.ceil(value)


def _propagate_domains(names, bounds, rows):
    """Tighten a working copy. Limit visits even for cyclic bound dependencies."""
    adjacent = [[] for _ in bounds]
    for i, row in enumerate(rows):
        for j, _ in row.terms:
            adjacent[j].append(i)
    todo = deque(range(len(rows)))
    queued = bytearray([1]) * len(rows)
    # Charge both scanning rows and visiting affected columns. A reverse
    # chain can span many rows without requiring repeated whole-matrix scans.
    budget = 32 * (len(rows) + sum(map(len, adjacent)))
    oversized = False
    while todo and budget > 0:
        i = todo.popleft()
        queued[i] = 0
        budget -= 1 + len(rows[i].terms)
        for j, side, value in _row_projections(rows[i], bounds):
            old = bounds[j][side]
            if old is not None and (value >= old if side else value <= old):
                continue
            if abs(value) > _LIMIT:
                # Never clip to a machine bound. Another row may supply a
                # stronger, representable endpoint even if this one cannot.
                oversized = True
                continue
            bounds[j][side] = value
            lo, hi = bounds[j]
            if lo is not None and hi is not None and lo > hi:
                raise UnsupportedModel(f"empty integer domain for {names[j]} after row {rows[i].name}")
            if budget <= 0:
                continue
            budget -= len(adjacent[j])
            for k in adjacent[j]:
                if not queued[k]:
                    queued[k] = 1
                    todo.append(k)

    for name, (lo, hi) in zip(names, bounds):
        if lo is None or hi is None:
            side = "lower and upper" if lo is None and hi is None else ("lower" if lo is None else "upper")
            reason = "work limit reached" if budget <= 0 and rows else "no further row implications"
            if oversized:
                reason += ", derived values outside FlatZinc range skipped"
            raise UnsupportedModel(
                f"possibly unbounded variable domain for {name}: no finite bound for {side} side "
                f"after singleton and multi-variable row propagation ({reason})")


def _finite_domains(names, raw_bounds, rows):
    """Keep the historical singleton conversion for every already supported model."""
    inferred = [list(pair) for pair in raw_bounds]
    for row in rows:
        if len(row.terms) != 1:
            continue
        j, a = row.terms[0]
        orig_lo, orig_hi = raw_bounds[j]
        if orig_lo is not None and orig_hi is not None:
            continue
        left, right = (row.lower, row.upper) if a > 0 else (row.upper, row.lower)
        if orig_lo is None and left is not None:
            value = math.ceil(left / a)
            if inferred[j][0] is None or value > inferred[j][0]:
                inferred[j][0] = value
        if orig_hi is None and right is not None:
            value = math.floor(right / a)
            if inferred[j][1] is None or value < inferred[j][1]:
                inferred[j][1] = value
    if any(None in pair for pair in inferred):
        _propagate_domains(names, inferred, rows)
    # Intermediate finite bounds help other columns, but only missing MPS
    # endpoints are filled in the exported model and original-solution check.
    finite = []
    count = 0
    for name, (lo, hi), (new_lo, new_hi) in zip(names, raw_bounds, inferred):
        count += int(lo is None) + int(hi is None)
        lo = new_lo if lo is None else lo
        hi = new_hi if hi is None else hi
        if lo > hi:
            raise UnsupportedModel(f"empty integer domain for {name}")
        finite.append((_safe(lo, f"lower bound for {name}"), _safe(hi, f"upper bound for {name}")))
    return finite, count


def _check_fixed_names(line, section, spellings):
    """Reject fixed cards whose names would be changed by free-format tokenization."""
    if section not in {"ROWS", "COLUMNS", "RHS", "RANGES", "BOUNDS"} or "\t" in line:
        return
    card = line.rstrip("\r\n").ljust(61)
    # Columns 2–3, 5–12, 15–22, 25–36, 40–47, 50–61 are the fixed fields.
    if any(card[pos] != " " for pos in (0, 3, 12, 13, 22, 23, 36, 37, 38, 47, 48)):
        return
    field2, field3, field4, field5 = (card[a:b].strip() for a, b in
                                      ((4, 12), (14, 22), (24, 36), (39, 47)))
    if section == "ROWS":
        plausible_fixed = card[1:3].strip() in {"L", "G", "E", "N"} and not card[12:].strip()
    elif section == "BOUNDS":
        plausible_fixed = field3 and (field4 or card[1:3].strip() in {"BV", "FR", "MI", "PL"})
    else:
        plausible_fixed = field3 and (_DECIMAL.fullmatch(field4) or field3 == "'MARKER'")
    if not plausible_fixed:
        return
    if any(" " in field for field in (field2, field3, field5)):
        raise UnsupportedModel("embedded spaces in a fixed-format MPS name")
    if field3 == "'MARKER'":
        return
    # Distinct fixed identifiers may also differ only by *leading* padding.
    # Free tokenization would merge e.g. two columns touching disjoint rows.
    fields = {
        "ROWS": (("row", 4),),
        "COLUMNS": (("column", 4), ("row", 14), ("row", 39)),
        "RHS": (("rhs", 4), ("row", 14), ("row", 39)),
        "RANGES": (("ranges", 4), ("row", 14), ("row", 39)),
        "BOUNDS": (("bounds", 4), ("column", 14)),
    }
    for namespace, start in fields[section]:
        raw = card[start:start+8]
        name = raw.strip()
        if name and not name.startswith("$") and spellings.setdefault((namespace, name), raw) != raw:
            raise UnsupportedModel(f"ambiguous fixed-field padding for {namespace} {name}")


class _Reader:
    def __init__(self):
        self.section = ""
        self.seen = set()
        self.sense = None
        self.objective_name = None
        self.row_types = {}
        self.entries = {}
        self.columns = {}
        self.marked = set()
        self.in_integer = False
        self.previous_column = None
        self.rhs = {}
        self.ranges = {}
        self.bounds = {}
        self.vectors = {}
        self.fixed_spellings = {}

    def _sense(self, s):
        choices = {"MIN": "min", "MINIMIZE": "min", "MAX": "max", "MAXIMIZE": "max"}
        value = choices.get(s.upper())
        if value is None or self.sense is not None and self.sense != value:
            raise UnsupportedModel(f"unknown or conflicting objective sense {s}")
        self.sense = value

    def _vector(self, name):
        if self.vectors.setdefault(self.section, name) != name:
            raise UnsupportedModel(f"multiple {self.section} vectors")

    def _pairs(self, target, tokens):
        for key, val in zip(tokens[::2], tokens[1::2]):
            if key not in self.row_types:
                raise UnsupportedModel(f"unknown row {key}")
            if key in target:
                raise UnsupportedModel(f"duplicate entry for {key}")
            target[key] = _number(val)

    def _section(self, name):
        order = ("NAME", "OBJSENSE", "OBJNAME", "ROWS", "COLUMNS", "RHS", "RANGES", "BOUNDS", "ENDATA")
        if name in self.seen or (self.section and order.index(name) < order.index(self.section)
                                and {self.section, name} != {"OBJNAME", "OBJSENSE"}):
            raise UnsupportedModel(f"duplicate or out-of-order section {name}")
        if self.in_integer:
            raise UnsupportedModel("unterminated INTORG marker")
        if self.section == "OBJSENSE" and self.sense is None:
            raise UnsupportedModel("missing OBJSENSE value")
        if self.section == "OBJNAME" and self.objective_name is None:
            raise UnsupportedModel("missing OBJNAME value")
        self.section = name
        self.seen.add(name)

    def line(self, line):
        s = line.strip()
        if s.upper().startswith("*SENSE:"):
            self._sense(s.split(":", 1)[1].strip())
            return
        if not s or line.startswith("*"):
            return
        if s.startswith(("*", "$")):
            raise UnsupportedModel("ambiguous leading comment or identifier on an MPS data record")
        _check_fixed_names(line, self.section, self.fixed_spellings)
        tokens = re.split(r"(?:^|\s)\$", s, maxsplit=1)[0].split()
        if not tokens:
            return
        first = tokens[0].upper()
        if first in {"NAME", "OBJSENSE", "OBJNAME"} and len(tokens) <= 2 and not line[0].isspace():
            self._section(first)
            if len(tokens) == 2 and first == "OBJSENSE":
                self._sense(tokens[1])
            if len(tokens) == 2 and first == "OBJNAME":
                self.objective_name = tokens[1]
            return
        if first in {"ROWS", "COLUMNS", "RHS", "RANGES", "BOUNDS", "ENDATA"} and len(tokens) == 1:
            self._section(first)
            return
        if self.section == "OBJSENSE" and len(tokens) == 1:
            self._sense(tokens[0])
        elif self.section == "OBJNAME" and len(tokens) == 1 and self.objective_name is None:
            self.objective_name = tokens[0]
        elif self.section == "ROWS" and len(tokens) == 2:
            kind, row = tokens
            if kind not in {"L", "G", "E", "N"} or row in self.row_types:
                raise UnsupportedModel(f"unsupported or duplicate row {s}")
            self.row_types[row] = kind
            self.entries[row] = {}
        elif self.section == "COLUMNS":
            if len(tokens) == 3 and tokens[1].strip("'") == "MARKER":
                flag = tokens[2].strip("'")
                if flag not in {"INTORG", "INTEND"} or (flag == "INTORG") == self.in_integer:
                    raise UnsupportedModel(f"invalid integer marker {flag}")
                self.in_integer = flag == "INTORG"
                self.previous_column = None
                return
            if len(tokens) in {2, 4} and line[:14].isspace() and self.previous_column is not None:
                tokens.insert(0, self.previous_column)
            if len(tokens) not in {3, 5}:
                raise UnsupportedModel(f"unsupported column record {s}")
            name = tokens[0]
            if name in self.columns and (name in self.marked) != self.in_integer:
                raise UnsupportedModel(f"conflicting integer markers for {name}")
            j = self.columns.setdefault(name, len(self.columns))
            if self.in_integer:
                self.marked.add(name)
            self.previous_column = name
            for row, value in zip(tokens[1::2], tokens[2::2]):
                if row not in self.entries or j in self.entries[row]:
                    raise UnsupportedModel(f"unknown row or duplicate coefficient {row}/{name}")
                self.entries[row][j] = _number(value)
        elif self.section in {"RHS", "RANGES"} and len(tokens) in {2, 3, 4, 5}:
            named = len(tokens) % 2 == 1
            self._vector(tokens[0] if named else "")
            self._pairs(self.rhs if self.section == "RHS" else self.ranges, tokens[int(named):])
        elif self.section == "BOUNDS":
            valued = first in {"LO", "UP", "FX", "LI", "UI"}
            if not valued and first not in {"BV", "FR", "MI", "PL"}:
                raise UnsupportedModel(f"unsupported MPS bound type {first}")
            expected = 3 if valued else 2
            if len(tokens) not in {expected, expected + 1}:
                raise UnsupportedModel(f"invalid bound {s}")
            named = int(len(tokens) == expected + 1)
            self._vector(tokens[1] if named else "")
            name = tokens[1 + named]
            if name not in self.columns:
                raise UnsupportedModel(f"bound on unknown column {name}")
            self.bounds.setdefault(name, []).append((first, _number(tokens[-1]) if valued else None))
        else:
            raise UnsupportedModel(f"unsupported MPS record in {self.section or 'preamble'}: {s}")

    def finish(self, *, prepare_minizinc=True):
        if not {"ROWS", "COLUMNS", "ENDATA"} <= self.seen or not self.columns:
            raise UnsupportedModel("missing ROWS, COLUMNS, ENDATA, or variables")
        objectives = [r for r, t in self.row_types.items() if t == "N"]
        if len(objectives) != 1 or self.objective_name not in {None, objectives[0]}:
            raise UnsupportedModel("expected one unambiguous objective row")
        obj = objectives[0]
        if obj in self.ranges:
            raise UnsupportedModel("RANGES on the objective")
        raw_bounds = [_domain(n, n in self.marked, self.bounds.get(n, [])) for n in self.columns]
        zero = Fraction(0)
        costs = [self.entries[obj].get(i, zero) for i in range(len(raw_bounds))]
        constant = -self.rhs.get(obj, zero)  # MPS puts the objective offset on its RHS.
        rows = [Row(n, *_row_limits(k, self.rhs.get(n, zero), self.ranges.get(n)),
                    tuple((j, a) for j, a in self.entries[n].items() if a))
                for n, k in self.row_types.items() if n != obj]
        names = list(self.columns)
        bounds, derived = _finite_domains(names, raw_bounds, rows)
        scale, data, mapping = _scaled_data(bounds, rows, costs, constant) if prepare_minizinc else (1, None, None)
        return Model(names, self.sense or "min", bounds, rows, costs, constant, scale, data,
                     derived_bound_count=derived, objective_reduction=mapping)


def read_mps(path, *, prepare_minizinc=True) -> Model:
    path = Path(path)
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    reader = _Reader()
    with opener(path, "rt", encoding="utf-8-sig") as stream:
        for lineno, line in enumerate(stream, 1):
            try:
                reader.line(line)
            except UnsupportedModel as exc:
                raise UnsupportedModel(f"{path.name}:{lineno}: {exc}") from exc
    return reader.finish(prepare_minizinc=prepare_minizinc)
