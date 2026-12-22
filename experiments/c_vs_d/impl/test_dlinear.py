"""Offline tests. Run in the kit's Python with the application on PYTHONPATH."""
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from mip_to_cp.mip_baseline import solve_mip
from mip_to_cp.mps import read_mps
from dlinear import build


MSC = {"id": "org.local.mip.flat", "name": "Linear MIP writer", "version": "1.0",
       "executable": "unused", "tags": ["int"], "supportsFzn": True}


def inputs(cost, offset=0, sense="min"):
    return SimpleNamespace(names=range(len(cost)), sense=sense,
                           _data={"cost": cost, "offset": offset})


def sample():
    return dict(version="1.0",
                variables={"a": {"type": "int", "domain": [[-2, 4]]},
                           "b": {"type": "int", "domain": [[-3, 3]]}},
                arrays={"x": {"a": ["a", "b"]}}, constraints=[],
                solve={"method": "minimize", "objective": "a"})


class LinearTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.w = Path(t.name)
        self.mps = self.w / "candidate.mps"

    def compile(self, source=None):
        mz = os.environ.get("MIPCP_MINIZINC") or shutil.which("minizinc")
        if not mz:
            self.skipTest("Set MIPCP_MINIZINC to enable native MiniZinc checks")
        (self.w / "linear.msc").write_text(json.dumps(MSC))
        args = [str(Path(mz).resolve()), "-c", "-O0", "--solver", "./linear.msc",
                "--output-mode", "json", "--fzn-format", "json", "model.mzn"]
        if source is not None:
            (self.w / "model.mzn").write_text(source)
        else:
            args.append("instance.dzn")
        p = subprocess.run(args, cwd=self.w, capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads((self.w / "model.fzn.json").read_text())

    def solve(self, doc, m, expect=None):
        stats = build(doc, m, self.mps, ozn_path=self.w / "model.ozn")
        run = solve_mip(self.mps, self.w / "run", seconds=10, workers=1)
        if expect is None:
            self.assertEqual(run["status"], "INFEASIBLE", run)
            return
        self.assertEqual(run["status"], "OPTIMAL", run)
        self.assertAlmostEqual(run["objective"], expect)
        self.assertAlmostEqual(run["bound"], expect)
        self.assertEqual(len(run["values"]), stats["ncols"])
        x = [round(run["values"][j]) if isinstance(j, str) else j for j in stats["projection"]]
        self.assertEqual(sum(a * b for a, b in zip(m._data["cost"], x)) + m._data["offset"], expect)
        return x, stats

    def test_original_scaled(self):
        path = self.w / "original.mps"
        path.write_text("""NAME          CHOICE
ROWS
 N  COST
 E  ASSIGN
COLUMNS
    A         COST              2.50   ASSIGN               1
    B         COST              2.50   ASSIGN               1
    C         COST              3.75   ASSIGN               1
RHS
    RHS1      ASSIGN               1   COST             -1.25
BOUNDS
 BV BND1      A
 BV BND1      B
 BV BND1      C
ENDATA
""")
        m = read_mps(path)
        m.write_linear(self.w)
        x, stats = self.solve(self.compile(), m, 15)
        self.assertEqual(m.verify(x), 3.75)
        self.assertEqual(stats["objective_offset"], 5)

    def test_alias_and_max(self):
        f = self.compile("""array [1..5] of var -5..10: x :: add_to_output;
constraint x[1]<=-2;
constraint x[2]=0;
constraint x[3] < x[1];
constraint x[5] = x[4];
constraint x[4]=x[1]+x[2];
var int: objective=-2+sum(x);
solve maximize objective;""")
        x, _ = self.solve(f, inputs([1]*5, -2, "max"), -11)
        self.assertEqual(x, [-2, 0, -3, -2, -2])

    def test_continuous(self):
        f = self.compile("""array [1..3] of var 0..5: x :: add_to_output;
var -1.5..2.5: t;
constraint 2*int2float(x[2])+0.25*int2float(x[3])<=t;
constraint t >= -5.5;
constraint x[1] + x[2] = 3;
var int: objective=sum(x);
solve maximize objective;""")
        x, s = self.solve(f, inputs([1]*3, 0, "max"), 8)
        self.assertLess(s["n_integer"], s["ncols"])
        self.assertEqual(x, [3, 0, 5])

    def test_bool(self):
        f = self.compile("""array [1..3] of var 0..1: x :: add_to_output;
var bool: b;var bool: d;
constraint bool2int(b)=x[1];
constraint bool2int(d)=x[2];
constraint b \\/ not d;
constraint 1 <= sum(x);
var int: objective=2+x[1]-x[2];
solve minimize objective;""")
        self.solve(f, inputs([1, -1, 0], 2), 2)

    def test_boolean_hulls(self):
        for a in (0, 1):
            for b in (0, 1):
                for op in ("array_bool_and", "array_bool_or"):
                    d = sample()
                    d["variables"]["z"] = {"type": "bool"}
                    d["constraints"] = [{"id": op, "args": [[bool(a), bool(b)], "z"]},
                                        {"id": "bool2int", "args": ["z", "a"]}]
                    self.solve(d, inputs([1, 0]), a & b if op.endswith("_and") else a | b)

    def test_free_integer_and_constant_objective(self):
        f = self.compile("""array [1..2] of var 0..1: x :: add_to_output;
var int:y;
constraint 2*y <= -1;
constraint 2*y + sum(x)>=0;
var int: objective=0;
solve minimize objective;""")
        x, _ = self.solve(f, inputs([0, 0]), 0)
        self.assertEqual(x, [1, 1])

    def test_fixed(self):
        f = self.compile("""array [1..2] of var 0..1: x :: add_to_output = [0,1];
var int: objective=1;
solve maximize objective;""")
        x, _ = self.solve(f, inputs([0, 1], 0, "max"), 1)
        self.assertEqual(x, [0, 1])

    def test_unsat_at_compilation(self):
        f = self.compile("""array [1..2] of var 0..1: x :: add_to_output;
constraint x[1]>=3;
var int: objective=sum(x);
solve maximize objective;""")
        with self.assertRaises(ValueError):
            build(f, inputs([1, 1], 0, "max"), self.mps)

    def test_infeasible_constant_row(self):
        d = sample()
        d["constraints"].append({"id": "bool_eq", "args": [False, True]})
        self.solve(d, inputs([1, 0]))

    def test_disjoint_domain(self):
        d = sample()
        d["variables"]["a"]["domain"] = [[-3, -2], [2, 4]]
        d["constraints"] = [{"id": "int_le", "args": [-1, "a"]}]
        x, stats = self.solve(d, inputs([1, 0]), 2)
        self.assertEqual(stats["n_interval_selectors"], 2)
        self.assertEqual(x[0], 2)

    def test_reject(self):
        for name, args in [
            ("int_times", ["a", "b", "a"]), ("int_le_reif", ["a", "b", True]),
            ("float_lt", ["a", "b"]), ("int_eq", ["a", "missing"]),
            ("int_lin_le", [[2, 3], ["a"], 2]), ("int_eq", ["a", 10**20]),
            ("int_lin_eq", [[0.5], ["b"], 0]),
            ("float_lin_eq", [[1e-10], ["b"], 0]),
            ("float_lin_eq", [[float("nan")], ["a"], 0]),
        ]:
            with self.subTest(name=name):
                d = sample()
                d["constraints"] = [dict(id=name, args=args)]
                with self.assertRaises(ValueError):
                    build(d, inputs([1, 0]), self.mps)
                self.assertFalse(self.mps.exists())

    def test_enumerated_integer_instances(self):
        rnd = random.Random(738)
        for _ in range(24):
            d = sample()
            a, b = rnd.randint(-5, 5), rnd.randint(-5, 5)
            c, e = rnd.randint(-3, 3), rnd.randint(-3, 3)
            rhs = rnd.randint(-6, 6)
            d["constraints"] = [
                {"id": "int_lin_le", "args": [[a + 1, -1, b, -3], ["a", "a", "b", 2], rhs - 6]},
                {"id": "int_lt", "args": ["a", "b"]}]
            costs = [c * x + e * y + 4 for x in range(-2, 5) for y in range(-3, 4)
                     if a*x + b*y <= rhs and x < y]
            self.solve(d, inputs([c, e], 4), min(costs, default=None))


if __name__ == "__main__":
    unittest.main()
